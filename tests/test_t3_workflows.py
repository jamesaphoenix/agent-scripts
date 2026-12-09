"""Tests for centralized T3 Code workflows and recurring AI jobs registry."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "workflows" / "sync-workflows.py"

spec = importlib.util.spec_from_file_location("sync_workflows", SCRIPT_PATH)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_registry(workflows: dict) -> dict:
    return {
        "version": 1,
        "machines": {
            "macbook-pro": {
                "name": "MacBook Pro",
                "user": "jamesaphoenix",
                "tailscale": "macbook-pro",
                "role": "Dev laptop",
            },
            "mac-studio": {
                "name": "Mac Studio",
                "user": "jamesphoenix",
                "tailscale": "jamess-mac-studio",
                "role": "Always-on host",
            },
        },
        "workflows": workflows,
    }


def make_recurring(jobs: dict) -> dict:
    return {
        "version": 1,
        "runners": ["grokbot", "t3-task", "t3-workflow", "cron"],
        "hosts": ["macbook-pro", "mac-studio", "grokbot-cloud", "a-series-ci", "a-series-hosting"],
        "jobs": jobs,
    }


class T3WorkflowsSyncTests(unittest.TestCase):
    def test_repo_registries_and_table_are_valid(self) -> None:
        wf_dir = REPO_ROOT / "workflows"
        reg = mod.load_registry(wf_dir)
        rec = mod.load_recurring_jobs(wf_dir)
        self.assertEqual(mod.validate_registry(wf_dir, reg), [])
        self.assertEqual(mod.validate_recurring_jobs(wf_dir, rec, reg), [])
        expected_md = mod.render_recurring_jobs_markdown(rec)
        self.assertEqual((wf_dir / "RECURRING-JOBS.md").read_text(encoding="utf-8"), expected_md)

    def test_rejects_multi_machine_and_hardcoded_home_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "bad.ts").write_text('const p = "/Users/jamesaphoenix/repo";\n', encoding="utf-8")
            reg = make_registry({
                "bad.ts": {
                    "machine": ["macbook-pro", "mac-studio"],
                    "enabled": True,
                    "trigger": "t3-schedule",
                    "purpose": "Invalid multi-machine entry",
                }
            })
            (wf_dir / "registry.json").write_text(json.dumps(reg), encoding="utf-8")
            errors = mod.validate_registry(wf_dir, reg)
            self.assertTrue(any("'machine' must be a single string" in e for e in errors), errors)
            self.assertTrue(any("hardcoded /Users/james[a]phoenix" in e for e in errors), errors)

    def test_rejects_unregistered_files_and_anthropic_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "stray.ts").write_text("export default {};\n", encoding="utf-8")
            (wf_dir / "secret.ts").write_text("const k = process.env.ANTHROPIC_API_KEY;\n", encoding="utf-8")
            reg = make_registry({
                "secret.ts": {
                    "machine": "mac-studio",
                    "enabled": True,
                    "trigger": "manual",
                    "purpose": "Should fail secret guard",
                }
            })
            errors = mod.validate_registry(wf_dir, reg)
            self.assertTrue(any("stray.ts" in e and "not registered" in e for e in errors), errors)
            self.assertTrue(any("ANTHROPIC_API_KEY" in e for e in errors), errors)

    def test_handoff_from_macbook_to_studio_removes_from_old_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / "workflows"
            mbp_dir = root / "mbp-t3-workflows"
            studio_dir = root / "studio-t3-workflows"
            wf_dir.mkdir()

            (wf_dir / "nightly.ts").write_text(
                'import os from "node:os";\nexport const home = os.homedir();\n',
                encoding="utf-8",
            )
            reg = make_registry({
                "nightly.ts": {
                    "machine": "macbook-pro",
                    "enabled": True,
                    "trigger": "t3-schedule",
                    "schedule": "0 8 * * *",
                    "purpose": "Nightly audit",
                }
            })
            mod.save_registry(wf_dir, reg)

            mod.sync_local_machine(wf_dir, mbp_dir, reg, "macbook-pro", apply=True)
            mod.sync_local_machine(wf_dir, studio_dir, reg, "mac-studio", apply=True)
            self.assertTrue((mbp_dir / "nightly.ts").is_file())
            self.assertFalse((mbp_dir / "nightly.ts").is_symlink())
            self.assertFalse((studio_dir / "nightly.ts").exists())

            rc = mod.main([
                "--workflows-dir", str(wf_dir),
                "--set-owner", "nightly.ts", "mac-studio",
            ])
            self.assertEqual(rc, 0)
            reg2 = mod.load_registry(wf_dir)
            self.assertEqual(reg2["workflows"]["nightly.ts"]["machine"], "mac-studio")

            mod.sync_local_machine(wf_dir, mbp_dir, reg2, "macbook-pro", apply=True)
            mod.sync_local_machine(wf_dir, studio_dir, reg2, "mac-studio", apply=True)
            self.assertFalse((mbp_dir / "nightly.ts").exists())
            self.assertTrue((studio_dir / "nightly.ts").is_file())

    def test_fleet_audit_flags_duplicate_active_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / "workflows"
            mbp_dir = root / "mbp-t3-workflows"
            wf_dir.mkdir()
            mbp_dir.mkdir()
            content = "export const ok = true;\n"
            (wf_dir / "dup.ts").write_text(content, encoding="utf-8")
            (mbp_dir / "dup.ts").write_text(content, encoding="utf-8")
            reg = make_registry({
                "dup.ts": {
                    "machine": "macbook-pro",
                    "enabled": True,
                    "trigger": "t3-schedule",
                    "purpose": "Duplicate test",
                }
            })
            rec = make_recurring({})
            mod.save_registry(wf_dir, reg)
            mod.save_recurring_jobs(wf_dir, rec)
            (wf_dir / "RECURRING-JOBS.md").write_text(mod.render_recurring_jobs_markdown(rec), encoding="utf-8")

            fake_remote = {"dup.ts": mod.sha256_bytes(content.encode("utf-8"))}
            with patch.object(mod, "scan_remote_target", return_value=fake_remote):
                rc = mod.main([
                    "--workflows-dir", str(wf_dir),
                    "--target-dir", str(mbp_dir),
                    "--machine", "macbook-pro",
                    "--audit", "--fleet",
                ])
            self.assertEqual(rc, 1)

    def test_recurring_jobs_validation_and_migration_grokbot_to_t3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / "workflows"
            (wf_dir / "prompts").mkdir(parents=True)
            (wf_dir / "prompts" / "sentry-triage.md").write_text(
                "Inspect Sentry issues and summarize top regressions.\n",
                encoding="utf-8",
            )
            (wf_dir / "sentry-triage.ts").write_text("export const v = 1;\n", encoding="utf-8")
            reg = make_registry({
                "sentry-triage.ts": {
                    "machine": "mac-studio",
                    "enabled": True,
                    "trigger": "t3-schedule",
                    "purpose": "Sentry triage workflow",
                }
            })
            rec = make_recurring({
                "sentry-triage": {
                    "runner": "grokbot",
                    "machine": "grokbot-cloud",
                    "enabled": True,
                    "schedule": "0 8 * * 1-5 Europe/London",
                    "project": "octospark",
                    "model": "claude-sonnet-5-5",
                    "fallbackModel": "gpt-6-luna",
                    "connectors": ["sentry-cli", "github", "grokbot-gateway"],
                    "promptFile": "prompts/sentry-triage.md",
                    "workflowFile": "sentry-triage.ts",
                    "purpose": "Morning Sentry triage",
                }
            })
            mod.save_registry(wf_dir, reg)
            mod.save_recurring_jobs(wf_dir, rec)
            self.assertEqual(mod.validate_recurring_jobs(wf_dir, rec, reg), [])

            # Migrate off grokbot -> t3-workflow on mac-studio, then -> cron on mac-studio
            rc = mod.main([
                "--workflows-dir", str(wf_dir),
                "--migrate-job", "sentry-triage",
                "--runner", "t3-workflow",
                "--job-machine", "mac-studio",
            ])
            self.assertEqual(rc, 0)
            migrated = mod.load_recurring_jobs(wf_dir)
            self.assertEqual(migrated["jobs"]["sentry-triage"]["runner"], "t3-workflow")
            self.assertEqual(migrated["jobs"]["sentry-triage"]["machine"], "mac-studio")
            md = (wf_dir / "RECURRING-JOBS.md").read_text(encoding="utf-8")
            self.assertIn("`sentry-triage`", md)
            self.assertIn("`t3-workflow`", md)
            self.assertIn("sentry-cli, github, grokbot-gateway", md)

            rc2 = mod.main([
                "--workflows-dir", str(wf_dir),
                "--migrate-job", "sentry-triage",
                "--runner", "cron",
                "--job-machine", "mac-studio",
            ])
            self.assertEqual(rc2, 0)
            migrated2 = mod.load_recurring_jobs(wf_dir)
            self.assertEqual(migrated2["jobs"]["sentry-triage"]["runner"], "cron")

    def test_recurring_jobs_rejects_missing_prompt_or_duplicate_workflow_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_dir = Path(tmp)
            (wf_dir / "dup.ts").write_text("export const x = 1;\n", encoding="utf-8")
            reg = make_registry({
                "dup.ts": {
                    "machine": "mac-studio",
                    "enabled": True,
                    "trigger": "t3-schedule",
                    "purpose": "Dup workflow",
                }
            })
            rec = make_recurring({
                "job-a": {
                    "runner": "grokbot",
                    "machine": "grokbot-cloud",
                    "enabled": True,
                    "schedule": "0 9 * * * UTC",
                    "model": "gpt-6-luna",
                    "connectors": ["github"],
                    "promptFile": "prompts/missing.md",
                    "workflowFile": "dup.ts",
                    "purpose": "Job A",
                },
                "job-b": {
                    "runner": "t3-workflow",
                    "machine": "mac-studio",
                    "enabled": True,
                    "schedule": "0 9 * * * UTC",
                    "model": "gpt-6-luna",
                    "connectors": [],
                    "prompt": "Run /Users/jamesaphoenix/repo",
                    "workflowFile": "dup.ts",
                    "purpose": "Job B",
                },
            })
            errors = mod.validate_recurring_jobs(wf_dir, rec, reg)
            self.assertTrue(any("does not exist" in e for e in errors), errors)
            self.assertTrue(any("hardcoded /Users/james[a]phoenix" in e for e in errors), errors)
            self.assertTrue(any("multiple enabled jobs claim workflowFile 'dup.ts'" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
