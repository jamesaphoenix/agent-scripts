import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SERVER = Path(__file__).resolve().parents[1] / "agent-loops" / "llama-server"
QWEN4 = Path("Qwen4-35B-A3B/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf")


class Qwen4LaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.model_dir = self.home / "models"
        self.runtime = self.home / ".local/opt/llama-qwen4/bin/llama-server"
        self.runtime.parent.mkdir(parents=True)
        self.runtime.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        self.runtime.chmod(0o755)

    def run_script(self, name, **overrides):
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"], **overrides}
        return subprocess.run(["/bin/bash", str(SERVER / name)], env=env,
                              capture_output=True, text=True)

    def test_foreground_defaults_use_the_studio_profile(self):
        first = self.model_dir / QWEN4
        first.parent.mkdir(parents=True)
        first.touch()
        result = self.run_script("serve.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = result.stdout.splitlines()
        for flag, value in {"--alias": "qwen4-35b-a3b", "--port": "8082",
                            "--parallel": "2", "--kv-unified-per-slot": "131072",
                            "--reasoning-effort": "low", "--spec-type": "draft-mtp",
                            "--spec-draft-n-max": "2", "--cache-reuse": "0"}.items():
            self.assertEqual(args[args.index(flag) + 1], value)

    def test_qwen4_spec_overrides_skip_draft_depth(self):
        first = self.model_dir / QWEN4
        first.parent.mkdir(parents=True)
        first.touch()
        for mode in ("none", "ngram-simple"):
            with self.subTest(mode=mode):
                result = self.run_script("serve.sh", LLAMA_SERVE_SPEC_TYPE=mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = result.stdout.splitlines()
                self.assertNotIn("--spec-draft-n-max", args)
                if mode == "none":
                    self.assertNotIn("--spec-type", args)
                else:
                    self.assertEqual(args[args.index("--spec-type") + 1], mode)

    def test_existing_plist_can_restart_previous_model(self):
        self.model_dir.mkdir()
        (self.model_dir / "legacy.gguf").touch()
        result = self.run_script("serve.sh", LLAMA_SERVE_MODEL="legacy.gguf",
                                 LLAMA_SERVE_ALIAS="previous", LLAMA_SERVE_BIN=str(self.runtime),
                                 LLAMA_SERVE_HOST="127.0.0.1", LLAMA_SERVE_PORT="9999",
                                 LLAMA_SERVE_REASONING_EFFORT="medium")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = result.stdout.splitlines()
        self.assertEqual(args[args.index("--alias") + 1], "previous")
        self.assertEqual(args[args.index("--reasoning-effort") + 1], "medium")
        self.assertNotIn("--lazy-mode", args)
        self.assertNotIn("--spec-draft-n-max", args)
        self.assertEqual(args[args.index("--cache-reuse") + 1], "256")

    def test_incomplete_qwen4_download_preserves_installed_plist(self):
        first = self.model_dir / QWEN4
        first.parent.mkdir(parents=True)
        first.write_bytes(b"first shard")
        plist = self.home / "Library/LaunchAgents/com.jud.llama-server.plist"
        plist.parent.mkdir(parents=True)
        plist.write_bytes(b"current configuration")
        result = self.run_script("install-launchd.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("00002-of-00002", result.stderr)
        self.assertEqual(plist.read_bytes(), b"current configuration")


if __name__ == "__main__":
    unittest.main()
