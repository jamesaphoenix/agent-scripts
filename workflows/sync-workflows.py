#!/usr/bin/env python3
"""Sync and audit centralized T3 Code workflows and recurring AI jobs.

Source of truth:
  agent-scripts/workflows/registry.json         (T3 durable workflow files -> single machine)
  agent-scripts/workflows/recurring-jobs.json   (ALL recurring jobs: grokbot, t3-task, t3-workflow, cron)
  agent-scripts/workflows/prompts/<job-id>.md   (portable prompt files)
  agent-scripts/workflows/RECURRING-JOBS.md     (generated overview table)

Runtime destination on each Mac for durable T3 workflow code:
  ~/.t3/workflows/

Files are copied atomically (never symlinked into ~/Desktop) so macOS TCC never
blocks Mac Studio's background T3 LaunchAgent. Every enabled workflow or recurring
job belongs to exactly one runner and one machine so schedules never double-fire.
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
JOB_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,80}$")
HARDCODED_HOME_RE = re.compile(r"/Users/jamesa?phoenix\b")
FORBIDDEN_SECRET_RES = [
    ("1Password ops_ token", re.compile(r"ops_[A-Za-z0-9._-]{20,}")),
    ("API key literal", re.compile(r"\b(?:sk-|ghp_|gho_|AIza)[A-Za-z0-9_-]{16,}")),
    ("ANTHROPIC_API_KEY reference", re.compile(r"\bANTHROPIC_API_KEY\b|op://api-keys/Anthropic/")),
]
VALID_TRIGGERS = ("t3-schedule", "grokbot-schedule", "cron", "manual", "webhook")
VALID_RUNNERS = ("grokbot", "t3-task", "t3-workflow", "cron")
VALID_JOB_HOSTS = ("macbook-pro", "mac-studio", "grokbot-cloud", "a-series-ci", "a-series-hosting")
MANIFEST_FILE = ".managed-workflows.json"
RECURRING_JOBS_FILE = "recurring-jobs.json"
RECURRING_JOBS_MD = "RECURRING-JOBS.md"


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


def load_recurring_jobs(workflows_dir: Path) -> dict[str, Any]:
    path = workflows_dir / RECURRING_JOBS_FILE
    if not path.is_file():
        return {
            "version": 1,
            "runners": list(VALID_RUNNERS),
            "hosts": list(VALID_JOB_HOSTS),
            "jobs": {},
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{RECURRING_JOBS_FILE} root must be a JSON object")
    return data


def save_recurring_jobs(workflows_dir: Path, data: dict[str, Any]) -> None:
    path = workflows_dir / RECURRING_JOBS_FILE
    encoded = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    atomic_write_bytes(path, encoded, mode=0o644)


def check_text_safety(label_prefix: str, text: str) -> list[str]:
    errors: list[str] = []
    if HARDCODED_HOME_RE.search(text):
        errors.append(
            f"{label_prefix}: contains hardcoded /Users/james[a]phoenix path; use $HOME / os.homedir() for portability"
        )
    for label, rx in FORBIDDEN_SECRET_RES:
        if rx.search(text):
            errors.append(f"{label_prefix}: contains forbidden {label}")
    return errors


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
        errors.extend(check_text_safety(filename, content))

    unregistered = sorted(on_disk - set(workflows.keys()))
    for name in unregistered:
        errors.append(f"{name}: exists in {workflows_dir} but is not registered in registry.json")

    return errors


def validate_recurring_jobs(
    workflows_dir: Path,
    recurring: dict[str, Any],
    registry: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    jobs = recurring.get("jobs")
    if not isinstance(jobs, dict):
        return [f"{RECURRING_JOBS_FILE}: must define a 'jobs' object"]

    valid_hosts = set(registry.get("machines", {}).keys()) | set(VALID_JOB_HOSTS)
    registered_workflows = registry.get("workflows", {})
    enabled_workflow_claims: dict[str, list[str]] = {}

    for job_id, entry in sorted(jobs.items()):
        prefix = f"recurring-jobs[{job_id}]"
        if not JOB_ID_RE.match(job_id):
            errors.append(f"{prefix}: id must match {JOB_ID_RE.pattern}")
        if not isinstance(entry, dict):
            errors.append(f"{prefix}: entry must be an object")
            continue

        runner = entry.get("runner")
        if runner not in VALID_RUNNERS:
            errors.append(f"{prefix}: 'runner' must be one of {list(VALID_RUNNERS)}, got {runner!r}")

        machine = entry.get("machine")
        if not isinstance(machine, str) or machine not in valid_hosts:
            errors.append(f"{prefix}: 'machine' must be a single string in {sorted(valid_hosts)}, got {machine!r}")
        elif runner in ("t3-task", "t3-workflow", "cron") and machine == "grokbot-cloud":
            errors.append(f"{prefix}: runner '{runner}' cannot use machine 'grokbot-cloud'")

        enabled = entry.get("enabled")
        if not isinstance(enabled, bool):
            errors.append(f"{prefix}: 'enabled' must be a boolean, got {enabled!r}")

        schedule = entry.get("schedule")
        if not isinstance(schedule, str) or not schedule.strip():
            errors.append(f"{prefix}: 'schedule' must be a non-empty string (include timezone)")

        model = entry.get("model")
        if not isinstance(model, str) or not model.strip():
            errors.append(f"{prefix}: 'model' must be a non-empty string")

        connectors = entry.get("connectors")
        if not isinstance(connectors, list) or not all(isinstance(c, str) and c.strip() for c in connectors):
            errors.append(f"{prefix}: 'connectors' must be a list of non-empty strings (may be empty [])")

        purpose = entry.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            errors.append(f"{prefix}: 'purpose' must be a non-empty string")

        prompt = entry.get("prompt")
        prompt_file = entry.get("promptFile")
        has_inline = isinstance(prompt, str) and bool(prompt.strip())
        has_file = isinstance(prompt_file, str) and bool(prompt_file.strip())
        if not has_inline and not has_file:
            errors.append(f"{prefix}: must specify either a non-empty 'prompt' or 'promptFile'")
        if has_inline:
            errors.extend(check_text_safety(f"{prefix}.prompt", prompt))
        if has_file:
            p_path = (workflows_dir / prompt_file).resolve()
            if not str(p_path).startswith(str(workflows_dir.resolve()) + os.sep):
                errors.append(f"{prefix}: promptFile '{prompt_file}' must stay inside {workflows_dir}")
            elif not p_path.is_file():
                errors.append(f"{prefix}: promptFile '{prompt_file}' does not exist")
            else:
                errors.extend(check_text_safety(f"{prefix}({prompt_file})", p_path.read_text(encoding="utf-8", errors="ignore")))

        wf_file = entry.get("workflowFile")
        if runner == "t3-workflow" and (not isinstance(wf_file, str) or not wf_file.strip()):
            errors.append(f"{prefix}: runner 't3-workflow' requires 'workflowFile'")
        if isinstance(wf_file, str) and wf_file.strip():
            if wf_file not in registered_workflows:
                errors.append(f"{prefix}: workflowFile '{wf_file}' is not registered in registry.json")
            elif enabled is True:
                wf_entry = registered_workflows[wf_file]
                if wf_entry.get("enabled") is not True:
                    errors.append(
                        f"{prefix}: enabled job references '{wf_file}' which is disabled in registry.json"
                    )
                if runner == "t3-workflow" and wf_entry.get("machine") != machine:
                    errors.append(
                        f"{prefix}: machine '{machine}' disagrees with registry.json owner '{wf_entry.get('machine')}' for '{wf_file}'"
                    )
                enabled_workflow_claims.setdefault(wf_file, []).append(f"{job_id} ({runner}@{machine})")

    for wf_file, claimants in sorted(enabled_workflow_claims.items()):
        if len(claimants) > 1:
            errors.append(
                f"recurring-jobs: multiple enabled jobs claim workflowFile '{wf_file}': {', '.join(claimants)}"
            )

    return errors


def _md_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()


def render_recurring_jobs_markdown(recurring: dict[str, Any]) -> str:
    jobs = recurring.get("jobs", {})
    active = [(jid, e) for jid, e in sorted(jobs.items()) if e.get("enabled") is True]
    paused = [(jid, e) for jid, e in sorted(jobs.items()) if e.get("enabled") is not True]

    lines = [
        "# Recurring AI Jobs Registry",
        "",
        "Generated from `recurring-jobs.json` by `./sync-workflows.py --sync-table`. "
        "Edit `recurring-jobs.json` (and `prompts/<id>.md` for long prompts), then regenerate rather than hand-editing this file.",
        "",
        "## Active Jobs",
        "",
    ]

    def append_table(items: list[tuple[str, dict[str, Any]]], empty_msg: str) -> None:
        if not items:
            lines.append(empty_msg)
            lines.append("")
            return
        lines.append("| Job ID | Runner | Machine | Schedule | Model | Connectors | Prompt | Purpose |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for jid, entry in items:
            connectors = ", ".join(entry.get("connectors") or []) or "-"
            prompt_ref = f"`{entry['promptFile']}`" if entry.get("promptFile") else "inline"
            model = str(entry.get("model", ""))
            if entry.get("fallbackModel"):
                model = f"{model} (fallback: {entry['fallbackModel']})"
            lines.append(
                f"| `{_md_cell(jid)}` | `{_md_cell(str(entry.get('runner', '')))}` | "
                f"`{_md_cell(str(entry.get('machine', '')))}` | {_md_cell(str(entry.get('schedule', '')))} | "
                f"`{_md_cell(model)}` | {_md_cell(connectors)} | {prompt_ref} | {_md_cell(str(entry.get('purpose', '')))} |"
            )
        lines.append("")

    append_table(active, "_No enabled recurring jobs registered yet._")
    lines.append("## Paused / Draft Jobs")
    lines.append("")
    append_table(paused, "_None._")
    return "\n".join(lines)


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
    parser = argparse.ArgumentParser(description="Sync and audit centralized T3 Code workflows and recurring AI jobs.")
    parser.add_argument("--workflows-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--target-dir", type=Path, default=Path.home() / ".t3" / "workflows")
    parser.add_argument("--machine", help="Override detected machine key (macbook-pro or mac-studio)")
    parser.add_argument("--apply", action="store_true", help="Copy assigned workflows and remove non-owned ones")
    parser.add_argument("--dry-run", action="store_true", help="Preview sync actions without modifying files")
    parser.add_argument("--audit", action="store_true", help="Validate registries and verify installed workflow state")
    parser.add_argument("--fleet", action="store_true", help="Include other fleet machines over Tailscale SSH")
    parser.add_argument("--set-owner", nargs=2, metavar=("FILE", "MACHINE"), help="Switch a workflow's single owner machine in registry.json")
    parser.add_argument("--enable", metavar="FILE", help="Set enabled=true for FILE in registry.json")
    parser.add_argument("--disable", metavar="FILE", help="Set enabled=false for FILE in registry.json")
    parser.add_argument("--list-jobs", action="store_true", help="Print all recurring jobs from recurring-jobs.json")
    parser.add_argument("--sync-table", action="store_true", help="Regenerate RECURRING-JOBS.md from recurring-jobs.json")
    parser.add_argument("--migrate-job", metavar="JOB_ID", help="Change a recurring job's runner and/or machine in recurring-jobs.json")
    parser.add_argument("--runner", choices=VALID_RUNNERS, help="Target runner for --migrate-job")
    parser.add_argument("--job-machine", choices=VALID_JOB_HOSTS, help="Target machine/host for --migrate-job")
    args = parser.parse_args(argv)

    workflows_dir = args.workflows_dir.resolve()
    registry = load_registry(workflows_dir)
    recurring = load_recurring_jobs(workflows_dir)

    if args.list_jobs:
        jobs = recurring.get("jobs", {})
        if not jobs:
            print("No recurring jobs registered in recurring-jobs.json.")
            return 0
        for jid, entry in sorted(jobs.items()):
            state = "ENABLED " if entry.get("enabled") else "disabled"
            connectors = ",".join(entry.get("connectors") or []) or "-"
            print(
                f"[{state}] {jid} | {entry.get('runner')}@{entry.get('machine')} | "
                f"{entry.get('schedule')} | model={entry.get('model')} | connectors={connectors}"
            )
        return 0

    if args.sync_table:
        errors = validate_recurring_jobs(workflows_dir, recurring, registry)
        if errors:
            print("Recurring jobs validation failed:", file=sys.stderr)
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1
        md = render_recurring_jobs_markdown(recurring)
        atomic_write_bytes(workflows_dir / RECURRING_JOBS_MD, md.encode("utf-8"), mode=0o644)
        print(f"Updated {workflows_dir / RECURRING_JOBS_MD}")
        return 0

    if args.migrate_job:
        jobs = recurring.setdefault("jobs", {})
        if args.migrate_job not in jobs:
            print(f"ERROR: job '{args.migrate_job}' not found in {RECURRING_JOBS_FILE}", file=sys.stderr)
            return 2
        if not args.runner and not args.job_machine:
            print("ERROR: --migrate-job requires --runner and/or --job-machine", file=sys.stderr)
            return 2
        entry = jobs[args.migrate_job]
        old_runner = entry.get("runner")
        old_machine = entry.get("machine")
        if args.runner:
            entry["runner"] = args.runner
        if args.job_machine:
            entry["machine"] = args.job_machine
        errors = validate_recurring_jobs(workflows_dir, recurring, registry)
        if errors:
            print("Migration rejected by validation:", file=sys.stderr)
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1
        save_recurring_jobs(workflows_dir, recurring)
        atomic_write_bytes(
            workflows_dir / RECURRING_JOBS_MD,
            render_recurring_jobs_markdown(recurring).encode("utf-8"),
            mode=0o644,
        )
        print(f"Migrated {args.migrate_job}: {old_runner}@{old_machine} -> {entry['runner']}@{entry['machine']}")
        print(f"Next: disable the old schedule on {old_runner}@{old_machine}, configure {entry['runner']}@{entry['machine']}, commit/push agent-scripts, and run --audit --fleet.")
        return 0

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
            print("Next: run sync-workflows.py --apply --fleet (and update any matching entry in recurring-jobs.json).")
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
    job_errors = validate_recurring_jobs(workflows_dir, recurring, registry)
    if reg_errors or job_errors:
        print("Registry validation failed:", file=sys.stderr)
        for err in [*reg_errors, *job_errors]:
            print(f"  - {err}", file=sys.stderr)
        return 1

    local_machine = detect_machine(registry, args.machine)

    if args.audit:
        issues: list[str] = []

        # Verify RECURRING-JOBS.md is in sync with recurring-jobs.json when present
        md_path = workflows_dir / RECURRING_JOBS_MD
        expected_md = render_recurring_jobs_markdown(recurring)
        if not md_path.is_file() or md_path.read_text(encoding="utf-8") != expected_md:
            issues.append(f"{RECURRING_JOBS_MD} is out of date; run ./sync-workflows.py --sync-table")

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
        total_jobs = len(recurring.get("jobs", {}))
        print(
            f"T3 workflow audit PASSED ({total_reg} durable workflow(s), "
            f"{total_jobs} recurring job(s), checked: {checked})."
        )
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
