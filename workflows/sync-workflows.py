#!/usr/bin/env python3
"""Sync and audit centralized T3 Code workflows with strict single-machine ownership.

Source of truth:
  agent-scripts/workflows/registry.json
  agent-scripts/workflows/<name>.(ts|mts|js|mjs)

Runtime destination on each machine:
  ~/.t3/workflows/

Files are copied atomically (never symlinked into ~/Desktop) so macOS TCC never
blocks Mac Studio's background T3 LaunchAgent. Every enabled workflow belongs to
exactly one machine (`macbook-pro` or `mac-studio`) so scheduled workflows never
double-fire across both Macs.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from typing import Any

WORKFLOW_FILE_RE = re.compile(r"^[A-Za-z0-9_][\w.-]*\.(ts|mts|js|mjs)$")
HARDCODED_HOME_RE = re.compile(r"/Users/jamesa?phoenix\b")
FORBIDDEN_SECRET_RES = [
    ("1Password ops_ token", re.compile(r"ops_[A-Za-z0-9._-]{20,}")),
    ("API key literal", re.compile(r"\b(?:sk-|ghp_|gho_|AIza)[A-Za-z0-9_-]{16,}")),
    ("ANTHROPIC_API_KEY reference", re.compile(r"\bANTHROPIC_API_KEY\b|op://api-keys/Anthropic/")),
]
VALID_TRIGGERS = ("t3-schedule", "grokbot-schedule", "manual", "webhook")
MANIFEST_FILE = ".managed-workflows.json"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def load_registry(workflows_dir: Path) -> dict[str, Any]:
    reg_path = workflows_dir / "registry.json"
    if not reg_path.is_file():
        raise FileNotFoundError(f"Registry not found: {reg_path}")
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("registry.json root must be a JSON object")
    return data


def save_registry(workflows_dir: Path, data: dict[str, Any]) -> None:
    reg_path = workflows_dir / "registry.json"
    encoded = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    atomic_write_bytes(reg_path, encoded, mode=0o644)


def detect_machine(registry: dict[str, Any], override: str | None = None) -> str:
    machines = registry.get("machines", {})
    if override:
        if override not in machines:
            raise ValueError(f"Unknown machine '{override}'; expected one of: {', '.join(sorted(machines))}")
        return override

    user = getpass.getuser()
    host = socket.gethostname().lower()
    for key, info in machines.items():
        if info.get("user") == user:
            return key
    for key, info in machines.items():
        ts = str(info.get("tailscale", "")).lower()
        if ts and (host == ts or host.startswith(ts + ".")):
            return key
    raise RuntimeError(f"Could not detect machine for user={user!r}, host={host!r}; pass --machine")


def validate_registry(workflows_dir: Path, registry: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    machines = registry.get("machines")
    if not isinstance(machines, dict) or not machines:
        errors.append("registry.json must define a non-empty 'machines' object")
        return errors

    workflows = registry.get("workflows")
    if not isinstance(workflows, dict):
        errors.append("registry.json must define a 'workflows' object")
        return errors

    # Track source files present in agent-scripts/workflows/
    on_disk = {
        p.name
        for p in workflows_dir.iterdir()
        if p.is_file() and WORKFLOW_FILE_RE.match(p.name)
    }

    for filename, entry in sorted(workflows.items()):
        if not WORKFLOW_FILE_RE.match(filename):
            errors.append(
                f"{filename}: invalid T3 workflow filename (must match {WORKFLOW_FILE_RE.pattern})"
            )
            continue
        if not isinstance(entry, dict):
            errors.append(f"{filename}: registry entry must be an object")
            continue

        machine = entry.get("machine")
        if not isinstance(machine, str) or machine not in machines:
            errors.append(
                f"{filename}: 'machine' must be a single string in {sorted(machines)}, got {machine!r}"
            )

        enabled = entry.get("enabled")
        if not isinstance(enabled, bool):
            errors.append(f"{filename}: 'enabled' must be a boolean, got {enabled!r}")

        trigger = entry.get("trigger")
        if trigger not in VALID_TRIGGERS:
            errors.append(
                f"{filename}: 'trigger' must be one of {list(VALID_TRIGGERS)}, got {trigger!r}"
            )

        purpose = entry.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            errors.append(f"{filename}: 'purpose' must be a non-empty string")

        src_file = workflows_dir / filename
        if not src_file.is_file():
            errors.append(f"{filename}: registered in registry.json but file is missing from {workflows_dir}")
            continue

        content = src_file.read_text(encoding="utf-8", errors="ignore")
        if HARDCODED_HOME_RE.search(content):
            errors.append(
                f"{filename}: contains hardcoded /Users/james[a]phoenix path; use os.homedir() / process.env.HOME for portability"
            )
        for label, rx in FORBIDDEN_SECRET_RES:
            if rx.search(content):
                errors.append(f"{filename}: contains forbidden {label}")

    unregistered = sorted(on_disk - set(workflows.keys()))
    for name in unregistered:
        errors.append(f"{name}: exists in {workflows_dir} but is not registered in registry.json")

    return errors


def desired_files_for_machine(registry: dict[str, Any], machine: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for filename, entry in sorted(registry.get("workflows", {}).items()):
        if entry.get("enabled") is True and entry.get("machine") == machine:
            result[filename] = entry
    return result


def read_managed_manifest(target_dir: Path) -> set[str]:
    manifest_path = target_dir / MANIFEST_FILE
    if not manifest_path.is_file():
        return set()
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = data.get("managed", [])
        return {str(x) for x in items if isinstance(x, str)}
    except Exception:
        return set()


def write_managed_manifest(target_dir: Path, managed: set[str], machine: str) -> None:
    payload = {
        "version": 1,
        "machine": machine,
        "managed": sorted(managed),
    }
    atomic_write_bytes(
        target_dir / MANIFEST_FILE,
        (json.dumps(payload, indent=2) + "\n").encode("utf-8"),
        mode=0o644,
    )


def scan_local_target(target_dir: Path) -> dict[str, str]:
    if not target_dir.is_dir():
        return {}
    found: dict[str, str] = {}
    for p in sorted(target_dir.iterdir()):
        if p.is_file() and WORKFLOW_FILE_RE.match(p.name):
            found[p.name] = sha256_file(p)
    return found


def scan_remote_target(ssh_target: str) -> dict[str, str]:
    remote_py = (
        "import hashlib, json, pathlib, re; "
        "d = pathlib.Path.home() / '.t3' / 'workflows'; "
        "rx = re.compile(r'^[A-Za-z0-9_][\\w.-]*\\.(ts|mts|js|mjs)$'); "
        "out = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() "
        "for p in sorted(d.iterdir()) if p.is_file() and rx.match(p.name)} if d.is_dir() else {}; "
        "print(json.dumps(out))"
    )
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh_target, f"python3 -c \"{remote_py}\""],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"SSH audit failed for {ssh_target}: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout.strip() or "{}")


def sync_local_machine(
    workflows_dir: Path,
    target_dir: Path,
    registry: dict[str, Any],
    machine: str,
    *,
    apply: bool,
) -> list[str]:
    desired = desired_files_for_machine(registry, machine)
    registered_all = set(registry.get("workflows", {}).keys())
    previously_managed = read_managed_manifest(target_dir)
    current = scan_local_target(target_dir)

    actions: list[str] = []
    prefix = "[apply]" if apply else "[dry-run]"

    if apply:
        target_dir.mkdir(parents=True, exist_ok=True)

    # Install or update workflows assigned to this machine
    for filename in sorted(desired):
        src_path = workflows_dir / filename
        dst_path = target_dir / filename
        src_bytes = src_path.read_bytes()
        src_hash = sha256_bytes(src_bytes)

        if dst_path.is_symlink():
            actions.append(f"  {prefix} {machine}: replace symlink with atomic copy {filename}")
            if apply:
                dst_path.unlink()
                atomic_write_bytes(dst_path, src_bytes, mode=0o644)
        elif current.get(filename) == src_hash:
            actions.append(f"  {prefix} {machine}: up-to-date {filename}")
        else:
            verb = "update" if filename in current else "install"
            actions.append(f"  {prefix} {machine}: {verb} {filename}")
            if apply:
                atomic_write_bytes(dst_path, src_bytes, mode=0o644)

    # Remove workflows that belong to another machine, are disabled, or were previously managed
    removals = sorted((set(current.keys()) & (registered_all | previously_managed)) - set(desired.keys()))
    for filename in removals:
        dst_path = target_dir / filename
        reason = "owned by another machine or disabled" if filename in registered_all else "removed from registry"
        actions.append(f"  {prefix} {machine}: remove {filename} ({reason})")
        if apply and (dst_path.exists() or dst_path.is_symlink()):
            dst_path.unlink()

    if not actions:
        actions.append(f"  {prefix} {machine}: no workflows assigned (target clean)")

    if apply:
        write_managed_manifest(target_dir, set(desired.keys()), machine)

    return actions


def sync_remote_machine(
    workflows_dir: Path,
    registry: dict[str, Any],
    machine: str,
    ssh_target: str,
    *,
    apply: bool,
) -> list[str]:
    desired = desired_files_for_machine(registry, machine)
    registered_all = set(registry.get("workflows", {}).keys())
    current = scan_remote_target(ssh_target)

    payload_files: dict[str, str] = {}
    actions: list[str] = []
    prefix = "[apply]" if apply else "[dry-run]"

    for filename in sorted(desired):
        src_text = (workflows_dir / filename).read_text(encoding="utf-8")
        src_hash = sha256_bytes(src_text.encode("utf-8"))
        if current.get(filename) == src_hash:
            actions.append(f"  {prefix} {machine} ({ssh_target}): up-to-date {filename}")
        else:
            verb = "update" if filename in current else "install"
            actions.append(f"  {prefix} {machine} ({ssh_target}): {verb} {filename}")
            payload_files[filename] = src_text

    removals = sorted((set(current.keys()) & registered_all) - set(desired.keys()))
    for filename in removals:
        actions.append(f"  {prefix} {machine} ({ssh_target}): remove {filename} (owned by another machine or disabled)")

    if not actions:
        actions.append(f"  {prefix} {machine} ({ssh_target}): no workflows assigned (target clean)")

    if apply:
        remote_script = """
import json, os, pathlib, sys, tempfile
data = json.load(sys.stdin)
target = pathlib.Path.home() / ".t3" / "workflows"
target.mkdir(parents=True, exist_ok=True)
manifest_path = target / ".managed-workflows.json"
prev = set()
if manifest_path.is_file():
    try:
        prev = set(json.loads(manifest_path.read_text()).get("managed", []))
    except Exception:
        prev = set()
desired = set(data["desired"])
registered = set(data["registered"])
for name, content in data["files"].items():
    dst = target / name
    if dst.is_symlink():
        dst.unlink()
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(target))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)
for name in sorted((prev | registered) - desired):
    dst = target / name
    if dst.exists() or dst.is_symlink():
        dst.unlink()
manifest = {"version": 1, "machine": data["machine"], "managed": sorted(desired)}
fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(target))
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write(json.dumps(manifest, indent=2) + "\\n")
os.chmod(tmp, 0o644)
os.replace(tmp, manifest_path)
"""
        stdin_payload = json.dumps({
            "machine": machine,
            "desired": sorted(desired.keys()),
            "registered": sorted(registered_all),
            "files": payload_files,
        })
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh_target, "python3 -"],
            input=stdin_payload,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Remote sync failed for {ssh_target}: {proc.stderr.strip() or proc.stdout.strip()}")

    return actions


def audit_machine_state(
    workflows_dir: Path,
    registry: dict[str, Any],
    machine: str,
    observed: dict[str, str],
) -> list[str]:
    issues: list[str] = []
    desired = desired_files_for_machine(registry, machine)
    registered = registry.get("workflows", {})

    for filename in sorted(desired):
        expected_hash = sha256_file(workflows_dir / filename)
        if filename not in observed:
            issues.append(f"{machine}: missing enabled workflow '{filename}' in ~/.t3/workflows/")
        elif observed[filename] != expected_hash:
            issues.append(f"{machine}: '{filename}' in ~/.t3/workflows/ differs from agent-scripts/workflows/{filename}")

    for filename in sorted(observed):
        if filename not in registered:
            issues.append(f"{machine}: unregistered stray workflow '{filename}' in ~/.t3/workflows/")
        elif filename not in desired:
            entry = registered[filename]
            owner = entry.get("machine")
            enabled = entry.get("enabled")
            issues.append(
                f"{machine}: '{filename}' must NOT be installed here (registry owner={owner!r}, enabled={enabled!r})"
            )

    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync and audit centralized T3 Code workflows.")
    parser.add_argument("--workflows-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--target-dir", type=Path, default=Path.home() / ".t3" / "workflows")
    parser.add_argument("--machine", help="Override detected machine key (macbook-pro or mac-studio)")
    parser.add_argument("--apply", action="store_true", help="Copy assigned workflows and remove non-owned ones")
    parser.add_argument("--dry-run", action="store_true", help="Preview sync actions without modifying files")
    parser.add_argument("--audit", action="store_true", help="Validate registry and verify installed workflow state")
    parser.add_argument("--fleet", action="store_true", help="Include other fleet machines over Tailscale SSH")
    parser.add_argument("--set-owner", nargs=2, metavar=("FILE", "MACHINE"), help="Switch a workflow's single owner machine in registry.json")
    parser.add_argument("--enable", metavar="FILE", help="Set enabled=true for FILE in registry.json")
    parser.add_argument("--disable", metavar="FILE", help="Set enabled=false for FILE in registry.json")
    args = parser.parse_args(argv)

    workflows_dir = args.workflows_dir.resolve()
    registry = load_registry(workflows_dir)

    if args.set_owner or args.enable or args.disable:
        workflows = registry.setdefault("workflows", {})
        machines = registry.get("machines", {})
        if args.set_owner:
            fname, new_machine = args.set_owner
            if fname not in workflows:
                print(f"ERROR: '{fname}' not found in registry.json", file=sys.stderr)
                return 2
            if new_machine not in machines:
                print(f"ERROR: unknown machine '{new_machine}'; valid: {', '.join(sorted(machines))}", file=sys.stderr)
                return 2
            old_machine = workflows[fname].get("machine")
            workflows[fname]["machine"] = new_machine
            save_registry(workflows_dir, registry)
            print(f"Updated {fname}: machine {old_machine} -> {new_machine}")
            print("Next: run sync-workflows.py --apply --fleet (and move any T3/Grokbot schedule to the new owner).")
        if args.enable:
            if args.enable not in workflows:
                print(f"ERROR: '{args.enable}' not found in registry.json", file=sys.stderr)
                return 2
            workflows[args.enable]["enabled"] = True
            save_registry(workflows_dir, registry)
            print(f"Enabled {args.enable} on owner machine {workflows[args.enable]['machine']}")
        if args.disable:
            if args.disable not in workflows:
                print(f"ERROR: '{args.disable}' not found in registry.json", file=sys.stderr)
                return 2
            workflows[args.disable]["enabled"] = False
            save_registry(workflows_dir, registry)
            print(f"Disabled {args.disable} across all machines")
        return 0

    reg_errors = validate_registry(workflows_dir, registry)
    if reg_errors:
        print("Registry validation failed:", file=sys.stderr)
        for err in reg_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    local_machine = detect_machine(registry, args.machine)

    if args.audit:
        issues: list[str] = []
        observed_by_machine: dict[str, dict[str, str]] = {}
        local_observed = scan_local_target(args.target_dir)
        observed_by_machine[local_machine] = local_observed
        issues.extend(audit_machine_state(workflows_dir, registry, local_machine, local_observed))

        if args.fleet:
            for key, info in sorted(registry.get("machines", {}).items()):
                if key == local_machine:
                    continue
                ssh_target = f"{info['user']}@{info['tailscale']}"
                try:
                    remote_observed = scan_remote_target(ssh_target)
                    observed_by_machine[key] = remote_observed
                    issues.extend(audit_machine_state(workflows_dir, registry, key, remote_observed))
                except Exception as exc:
                    issues.append(f"{key}: {exc}")

            # Explicit cross-machine duplicate check
            seen_on: dict[str, list[str]] = {}
            for m_key, files in observed_by_machine.items():
                for fname in files:
                    seen_on.setdefault(fname, []).append(m_key)
            for fname, owners in sorted(seen_on.items()):
                if len(owners) > 1:
                    issues.append(
                        f"DUPLICATE ACTIVE WORKFLOW: '{fname}' is present on multiple machines: {', '.join(owners)}"
                    )

        if issues:
            print("T3 workflow audit FAILED:", file=sys.stderr)
            for issue in issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1

        checked = ", ".join(sorted(observed_by_machine.keys()))
        total_reg = len(registry.get("workflows", {}))
        print(f"T3 workflow audit PASSED ({total_reg} registered workflow(s), checked: {checked}).")
        return 0

    apply = bool(args.apply and not args.dry_run)
    lines = sync_local_machine(workflows_dir, args.target_dir, registry, local_machine, apply=apply)
    if args.fleet:
        for key, info in sorted(registry.get("machines", {}).items()):
            if key == local_machine:
                continue
            ssh_target = f"{info['user']}@{info['tailscale']}"
            lines.extend(sync_remote_machine(workflows_dir, registry, key, ssh_target, apply=apply))

    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
