import fcntl
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'agent-loops/octospark-compute/prune_releases.py'
spec = importlib.util.spec_from_file_location('prune_releases', SCRIPT)
pruner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pruner)


class ReleaseRetentionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        self.root = self.state / 'releases'
        self.root.mkdir()
        (self.state / 'deploy.lock').touch()
        self.by_env = {}
        self.now = time.time() + 14 * 86400
        for env in ('prod', 'staging'):
            rows = []
            for i in range(7):
                sha = f'{i:012x}'
                release = self.root / f'{sha}-{env}-{i:08x}'
                (release / 'app/node_modules').mkdir(parents=True)
                for name in ('runtime.env', 'images.env', 'receive.py', 'render-host'):
                    (release / name).touch()
                (release / 'source.json').write_text(json.dumps({'sha': sha + '0' * 28}))
                os.utime(release, (100 + i, 100 + i))
                rows.append(release)
            self.by_env[env] = rows
            self.receipt(self.state / f'release-{env}.json', rows[-1])
            (self.state / f'current-media-{env}').symlink_to(rows[-1])
            renderer = 'current-render' if env == 'prod' else 'current-render-staging'
            (self.state / renderer).symlink_to(rows[-1])

    @staticmethod
    def receipt(path, release):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'release': str(release), 'renderRelease': str(release)}))

    def test_newest_three_are_per_environment_and_older_pins_survive(self):
        prod, staging = self.by_env['prod'], self.by_env['staging']
        self.receipt(self.state / 'database-checkpoints/restore/release-prod.json', prod[0])
        self.receipt(self.state / 'release-staging.json', staging[0])
        current = self.state / 'current-media-prod'
        current.unlink()
        current.symlink_to(prod[1])
        (self.root / 'unmanaged').symlink_to(self.state)
        candidates, _ = pruner.plan(self.state, {str(staging[1] / 'app')}, self.now)
        self.assertEqual(set(candidates), set(prod[2:4] + staging[2:4]))

    def test_dry_run_apply_and_repeat(self):
        with patch.object(pruner, 'live_paths', return_value=set()), patch.object(pruner.time, 'time', return_value=self.now):
            preview = pruner.run(self.state, False)
            self.assertEqual(len(preview['candidates']), 8)
            self.assertEqual(len(list(self.root.iterdir())), 14)
            applied = pruner.run(self.state, True)
            self.assertEqual(set(preview['candidates']), set(applied['removed']))
            self.assertEqual(pruner.run(self.state, True)['removed'], [])

    def test_incomplete_upload_gets_grace_and_mismatched_sha_is_preserved(self):
        old, malformed = self.by_env['prod'][:2]
        (old / 'render-host').unlink()
        (malformed / 'source.json').write_text(json.dumps({'sha': 'f' * 40}))
        for now, should_prune in [(time.time(), False), (self.now, True)]:
            candidates, _ = pruner.plan(self.state, set(), now)
            self.assertEqual(old in candidates, should_prune)
            self.assertNotIn(malformed, candidates)

    def test_invalid_current_receipt_prevents_changes(self):
        self.receipt(self.state / 'release-prod.json', self.state / 'outside')
        with patch.object(pruner, 'live_paths', return_value=set()):
            with self.assertRaises(ValueError):
                pruner.run(self.state, True)
        self.assertEqual(len(list(self.root.iterdir())), 14)

    def test_running_deployment_skips_prune(self):
        with (self.state / 'deploy.lock').open('r+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('skipped', pruner.run(self.state, True))
        self.assertEqual(len(list(self.root.iterdir())), 14)

    def test_mount_of_parent_aborts_before_removal(self):
        with patch.object(pruner, 'live_paths', return_value={str(self.state)}):
            with self.assertRaises(ValueError):
                pruner.run(self.state, True)
        self.assertEqual(len(list(self.root.iterdir())), 14)
