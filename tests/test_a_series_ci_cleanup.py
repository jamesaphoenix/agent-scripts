from pathlib import Path
import importlib.util, os, tempfile, time, unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('a_series_ci_cleanup', ROOT / 'agent-loops/a-series-ci/cleanup.py')
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def touch(path, age, now):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('x')
    os.utime(path, (now - age, now - age))
    return path


class PruneTmpTests(unittest.TestCase):
    def test_removes_only_stale_compile_cache_files_and_vitest_folders(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            cache = tmp / cleanup.COMPILE_CACHE / 'v24-x64'
            old_entry = touch(cache / 'old', 2 * 86400, now)
            fresh_entry = touch(cache / 'fresh', 3600, now)
            old_vitest = tmp / 'Kxjj_8tgnhSRXUyCIoxEz'
            touch(old_vitest / 'client' / 'a.js', 0, now)
            os.utime(old_vitest, (now - 7 * 3600, now - 7 * 3600))
            fresh_vitest = tmp / 'r2Snj0Vy_xpLxic3PCpIr'
            touch(fresh_vitest / 'client' / 'a.js', 0, now)
            unrelated = tmp / 'systemd-private-abc'
            touch(unrelated / 'f', 0, now)
            os.utime(unrelated, (now - 30 * 86400, now - 30 * 86400))

            dry = cleanup.prune_tmp(tmp, apply=False, now=now)
            self.assertEqual(sorted(dry), sorted([old_entry, old_vitest]))
            self.assertTrue(old_entry.exists() and old_vitest.exists())

            cleanup.prune_tmp(tmp, apply=True, now=now)
            self.assertFalse(old_entry.exists())
            self.assertFalse(old_vitest.exists())
            self.assertTrue(fresh_entry.exists())
            self.assertTrue(fresh_vitest.exists())
            self.assertTrue(unrelated.exists())

    def test_missing_tmp_is_harmless(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(cleanup.prune_tmp(Path(directory) / 'absent', apply=True), [])


if __name__ == '__main__':
    unittest.main()
