import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'agent-loops/a-series-hosting'
GIB = 1024 ** 3
HOST_RAM_GIB = 28
# Container limits from the app repos' compose files (GiB), by slice.
WORKLOADS = {
    'jud-prod': 5.9 + 2.7 + 0.5,       # octospark-prod, trace-learn-prod, two prod tunnels
    'jud-staging': 5.8 + 2.5 + 0.5,    # octospark-staging, trace-learn-staging, two staging tunnels
    'jud-data': 2 + 2,                 # two staging Postgres
    'jud-observability': 0.75,         # collector
}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse(name):
    return dict(re.findall(r'^(\w+)=(.+)$', (BASE / 'slices' / (name + '.slice')).read_text(), re.M))


def size(value):
    number, unit = re.fullmatch(r'(\d+)([MG])', value).groups()
    return int(number) * (GIB if unit == 'G' else 1024 ** 2)


class Slices(unittest.TestCase):
    def test_there_is_no_ci_slice_on_the_hosting_box(self):
        self.assertEqual(sorted(WORKLOADS), sorted(p.stem for p in (BASE / 'slices').glob('*.slice')))

    def test_budget_leaves_at_least_2_gib_for_the_system(self):
        total = sum(size(parse(n)['MemoryMax']) for n in WORKLOADS)
        self.assertLessEqual(total, (HOST_RAM_GIB - 2) * GIB)

    def test_each_slice_holds_its_workloads_and_prod_is_never_throttled(self):
        for name, need in WORKLOADS.items():
            data = parse(name)
            self.assertLess(size(data['MemoryHigh']), size(data['MemoryMax']), name)
            self.assertGreaterEqual(size(data['MemoryMax']), need * GIB, name)
        self.assertGreaterEqual(size(parse('jud-prod')['MemoryHigh']), WORKLOADS['jud-prod'] * GIB)

    def test_prod_and_data_do_not_swap_and_prod_outweighs_staging(self):
        self.assertEqual('0', parse('jud-prod')['MemorySwapMax'])
        self.assertEqual('0', parse('jud-data')['MemorySwapMax'])
        self.assertGreater(int(parse('jud-prod')['CPUWeight']), int(parse('jud-staging')['CPUWeight']))


class DiskCheck(unittest.TestCase):
    def setUp(self):
        self.mod = load(BASE / 'disk-check/disk-check.py', 'disk_check')

    def test_levels(self):
        level = self.mod.level
        self.assertEqual('ok', level({'used_pct': 50, 'inode_pct': 1, 'free_gib': 400}, 75, 85, 50))
        self.assertEqual('warning', level({'used_pct': 76, 'inode_pct': 1, 'free_gib': 200}, 75, 85, 50))
        self.assertEqual('critical', level({'used_pct': 86, 'inode_pct': 1, 'free_gib': 120}, 75, 85, 50))
        self.assertEqual('critical', level({'used_pct': 10, 'inode_pct': 90, 'free_gib': 800}, 75, 85, 50))
        self.assertEqual('critical', level({'used_pct': 60, 'inode_pct': 1, 'free_gib': 40}, 75, 85, 50))

    def test_a_critical_disk_alerts_once_then_daily_and_again_after_recovery(self):
        day = 86400
        self.assertTrue(self.mod.should_alert({}, 1000, day))
        self.assertFalse(self.mod.should_alert({'level': 'critical', 'last_alert': 1000}, 1000 + 3600, day))
        self.assertTrue(self.mod.should_alert({'level': 'critical', 'last_alert': 1000}, 1000 + day, day))
        self.assertTrue(self.mod.should_alert({'level': 'ok', 'last_alert': None}, 2000, day))

    def test_exit_code_drives_the_alert_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state.json'
            ok = ['--state', str(state), '--critical', '101', '--warn', '101', '--min-free-gib', '0']
            critical = ['--state', str(state), '--critical', '0']
            self.assertEqual(0, self.mod.main(ok))
            self.assertEqual(1, self.mod.main(critical))
            self.assertEqual(0, self.mod.main(critical))        # already alerted
            self.assertEqual('critical', json.loads(state.read_text())['level'])
            self.assertEqual(0, self.mod.main(ok))
            self.assertEqual(1, self.mod.main(critical))        # recovered, then critical again


class Alert(unittest.TestCase):
    def setUp(self):
        self.mod = load(BASE / 'alert/host-alert.py', 'host_alert')

    def test_payload_names_host_and_unit_and_is_idempotent_per_day(self):
        key, body = self.mod.payload('jud-disk-check.service', 'box-hosting', '2026-11-29', 'ops@example.com')
        self.assertEqual(['ops@example.com'], body['to'])
        self.assertIn('box-hosting', body['subject'])
        self.assertIn('Disk space is critical', body['text'])
        self.assertEqual(key, self.mod.payload('jud-disk-check.service', 'box-hosting', '2026-11-29', 'ops@example.com')[0])
        self.assertNotEqual(key, self.mod.payload('jud-disk-check.service', 'box-hosting', '2026-11-30', 'ops@example.com')[0])

    def test_rejects_unsafe_units_and_a_missing_recipient(self):
        for unit in ('a b', 'x;rm', ''):
            with self.assertRaises(ValueError):
                self.mod.payload(unit, 'host', '2026-11-29', 'ops@example.com')
        with self.assertRaises(ValueError):
            self.mod.payload('jud-disk-check.service', 'host', '2026-11-29', '')


class Units(unittest.TestCase):
    def test_every_job_alerts_on_failure_through_the_host_alert_unit(self):
        for unit in ('cleanup/jud-host-cleanup.service', 'disk-check/jud-disk-check.service', 'retention/10-apply.conf'):
            self.assertIn('OnFailure=jud-host-alert@%n.service', (BASE / unit).read_text(), unit)

    def test_cleanup_never_prunes_containers_volumes_or_tagged_images(self):
        code = '\n'.join(line for line in (BASE / 'cleanup/host-cleanup.sh').read_text().splitlines() if not line.lstrip().startswith('#'))
        for banned in ('container prune', 'volume prune', 'system prune', 'image prune -a', 'prune --all', ' rm -f', '--volumes'):
            self.assertNotIn(banned, code)
        self.assertIn('flock -n 9', code)

    def test_installer_refuses_other_hosts_and_reuses_the_shared_retention_tool(self):
        text = (BASE / 'install-hosting.sh').read_text()
        self.assertIn('does not look like the hosting box', text)
        self.assertIn('a-series-ci/retention/jud-image-retention.py', (BASE / 'retention/10-apply.conf').read_text())
        for path in re.findall(r'"\$(?:here|ci)/([^"$ ]+)"', text):
            if '*' in path:
                continue
            root = BASE if ('"$here/' + path) in text else ROOT / 'agent-loops/a-series-ci'
            self.assertTrue((root / path).exists(), path)

    def test_deploy_sshd_avoids_the_tailscale_ssh_port_and_admits_only_the_ci_box(self):
        text = (BASE / 'deploy-user/setup-deploy-sshd.sh').read_text()
        self.assertIn('PORT=2222', text)
        self.assertIn('AllowUsers jud-deploy@$CI_BOX', text)
        self.assertIn('PasswordAuthentication no', text)


if __name__ == '__main__':
    unittest.main()
