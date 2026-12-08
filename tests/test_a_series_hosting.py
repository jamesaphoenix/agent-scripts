import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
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

    def test_deduplicates_locally_before_calling_op_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            reads, sends = [], []
            def fake_read(ref):
                reads.append(ref)
                return 'tok'
            def fake_send(unit, host, day, recipient, sender, token):
                sends.append((unit, day))
                return {'status': 'accepted', 'provider_id': 'id-1'}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(0, self.mod.main(['jud-ups-check.service'], state_dir=tmp, host='hosting',
                                                  day='2026-12-08', recipient='ops@example.com',
                                                  reader=fake_read, sender=fake_send))
                self.assertEqual(0, self.mod.main(['jud-ups-check.service'], state_dir=tmp, host='hosting',
                                                  day='2026-12-08', recipient='ops@example.com',
                                                  reader=fake_read, sender=fake_send))
                self.assertEqual(0, self.mod.main(['jud-ups-check.service'], state_dir=tmp, host='hosting',
                                                  day='2026-12-09', recipient='ops@example.com',
                                                  reader=fake_read, sender=fake_send))
            self.assertEqual(2, len(reads), 'same-day repeat must not burn an op read')
            self.assertEqual([('jud-ups-check.service', '2026-12-08'), ('jud-ups-check.service', '2026-12-09')], sends)
            self.assertIn('"status": "already_sent"', out.getvalue())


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


def container(name, project=None, service=None, running=True, created='2026-11-29T10:00:00Z',
              policy='always', error='', status=None, cid=None):
    labels = {'com.docker.compose.project': project, 'com.docker.compose.service': service} if project else {}
    return {'Id': cid or name + '-id', 'Name': '/' + name, 'Created': created, 'Config': {'Labels': labels},
            'HostConfig': {'RestartPolicy': {'Name': policy}},
            'State': {'Running': running, 'Restarting': False, 'Error': error,
                      'Status': status or ('running' if running else 'exited')}}


class FakeDocker:
    def __init__(self, containers):
        self.containers, self.started = containers, []

    def inspect_all(self):
        return self.containers

    def start(self, cid):
        self.started.append(cid)
        for c in self.containers:
            if c['Id'] == cid:
                c['State'].update(Running=True, Status='running', Error='')
        return True


class StackCheck(unittest.TestCase):
    def setUp(self):
        self.mod = load(BASE / 'stack-check/stack-check.py', 'stack_check')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = self.dir / 'state.json'
        self.config = self.dir / 'config.json'
        self.config.write_text(json.dumps({'stacks': {
            'tl-staging': {'components': [
                {'project': 'tl-staging', 'service': 'api', 'health': {'project': 'trace-learn-staging', 'name': 'api', 'path': '/health'}}]},
            'data': {'components': [{'name': 'tl-staging-data-postgres-1'}]},
        }}))
        self.healthy = [container('tl-staging-api-1', 'tl-staging', 'api'), container('tl-staging-data-postgres-1')]
        self.probes = []

    def run_check(self, containers, *extra, probe=None, locked=False, **flags):
        docker = FakeDocker(containers)
        args = ['--config', str(self.config), '--state', str(self.state), '--lock', str(self.dir / 'lock'),
                '--disabled-flag', str(self.dir / 'disabled')] + list(extra)
        probe = probe or (lambda url: self.probes.append(url) or 200)
        code = self.mod.main(args, docker=docker, probe=probe, lock=lambda path: locked, **flags)
        return code, docker

    def test_healthy_stacks_pass_and_probe_the_port_from_the_registry(self):
        code, docker = self.run_check(self.healthy)
        self.assertEqual(0, code)
        self.assertEqual(['http://127.0.0.1:32180/health'], self.probes)
        self.assertEqual([], docker.started)

    def test_a_container_that_is_down_is_reported_not_started_and_fails_on_the_second_run(self):
        down = [self.healthy[0], container('tl-staging-data-postgres-1', running=False, error='exit 137')]
        self.assertEqual((0, []), (self.run_check(down)[0], FakeDocker(down).started))
        code, docker = self.run_check(down)
        self.assertEqual(1, code)
        self.assertEqual([], docker.started)

    def test_a_bind_failure_is_started_once_then_only_reported(self):
        error = 'driver failed: failed to bind host port 100.89.165.104:32433: cannot assign requested address'
        stuck = [self.healthy[0], container('tl-staging-data-postgres-1', running=False, error=error, status='created')]
        code, docker = self.run_check(stuck)
        self.assertEqual((0, ['tl-staging-data-postgres-1-id']), (code, docker.started))
        stuck[1]['State'].update(Running=False, Status='created', Error=error)   # fails to start again
        docker.start = lambda cid: self.fail('must not start twice in one boot')
        self.run_check(stuck)

    def test_the_allow_list_is_only_the_missing_address_error(self):
        self.assertEqual(('cannot assign requested address',), self.mod.HEAL_ERRORS)
        for error, policy in (('address already in use', 'always'), ('', 'always'),
                              ('cannot assign requested address', 'no'), ('cannot assign requested address', 'on-failure')):
            c = [self.healthy[0], container('tl-staging-data-postgres-1', running=False, error=error, policy=policy)]
            self.assertEqual([], self.run_check(c)[1].started, (error, policy))
            self.state.unlink(missing_ok=True)

    def test_an_older_stopped_rollback_container_is_never_started(self):
        error = 'cannot assign requested address'
        old = container('tl-staging-api-0', 'tl-staging', 'api', running=False, error=error, created='2026-11-28T10:00:00Z')
        code, docker = self.run_check([old] + self.healthy)
        self.assertEqual((0, []), (code, docker.started))
        self.assertEqual(['http://127.0.0.1:32180/health'], self.probes)

    def test_a_held_deploy_lock_or_maintenance_flag_skips_everything(self):
        down = [container('tl-staging-data-postgres-1', running=False, error='cannot assign requested address')]
        for _ in range(2):
            code, docker = self.run_check(down, locked=True)
            self.assertEqual((0, []), (code, docker.started))
        self.assertFalse(self.state.exists())
        (self.dir / 'disabled').write_text('')
        code, docker = self.run_check(down)
        self.assertEqual((0, []), (code, docker.started))
        self.assertFalse(self.state.exists())

    def test_the_real_lock_test_sees_a_held_flock(self):
        import fcntl
        path = self.dir / 'lock'
        self.assertFalse(self.mod.lock_held(str(path)))        # missing file is not held
        path.write_text('')
        self.assertFalse(self.mod.lock_held(str(path)))
        with open(path) as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertTrue(self.mod.lock_held(str(path)))

    def test_one_failed_probe_is_not_a_failure_but_two_in_a_row_are_and_name_the_check(self):
        bad = lambda url: 503
        self.assertEqual(0, self.run_check(self.healthy, probe=bad)[0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(1, self.run_check(self.healthy, probe=bad)[0])
        self.assertIn('tl-staging tl-staging/api health', out.getvalue())
        self.assertIn('http://127.0.0.1:32180/health answered 503', out.getvalue())
        self.assertEqual(0, self.run_check(self.healthy)[0])               # recovered
        self.assertEqual(0, self.run_check(self.healthy, probe=bad)[0])    # first sighting again

    def test_dry_run_starts_nothing_and_writes_no_state(self):
        stuck = [self.healthy[0], container('tl-staging-data-postgres-1', running=False, error='cannot assign requested address')]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code, docker = self.run_check(stuck, '--dry-run')
        self.assertEqual((0, []), (code, docker.started))
        self.assertIn('DRY RUN would docker start', out.getvalue())
        self.assertFalse(self.state.exists())

    def test_an_unreachable_docker_daemon_is_a_failure(self):
        class Broken:
            def inspect_all(self):
                raise RuntimeError('docker ps failed (is the daemon running?)')
        args = ['--config', str(self.config), '--state', str(self.state), '--lock', 'x', '--disabled-flag', str(self.dir / 'd')]
        self.assertEqual(0, self.mod.main(args, docker=Broken(), probe=lambda u: 200, lock=lambda p: False))
        self.assertEqual(1, self.mod.main(args, docker=Broken(), probe=lambda u: 200, lock=lambda p: False))

    def test_shipped_config_resolves_every_health_port_and_the_ports_it_names_exist(self):
        config = json.loads((BASE / 'stack-check/stack-check.json').read_text())
        registry = json.loads((ROOT / 'agent-loops/a-series-ci/ports.json').read_text())
        urls = [self.mod.health_url(c['health'], registry)
                for spec in config['stacks'].values() for c in spec['components'] if 'health' in c]
        self.assertIn('http://127.0.0.1:32181/health', urls)
        self.assertIn('http://127.0.0.1:32133/health/status', urls)
        self.assertEqual(5, len(urls))


class BootResilience(unittest.TestCase):
    wait = BASE / 'boot/wait-for-tailscale.sh'
    dropin = BASE / 'boot/10-jud-wait-tailscale.conf'

    def run_wait(self, addr_cmd, timeout='1'):
        env = dict(os.environ, JUD_WAIT_ADDR_CMD=addr_cmd, JUD_WAIT_TIMEOUT=timeout, JUD_WAIT_INTERVAL='1')
        return subprocess.run(['bash', str(self.wait)], env=env, capture_output=True, text=True, timeout=30)

    def test_the_wait_script_exits_zero_with_a_warning_when_the_address_never_appears(self):
        result = self.run_wait('echo 2: eth0 inet 192.168.1.5/24')
        self.assertEqual(0, result.returncode)
        self.assertIn('WARNING', result.stdout)

    def test_the_wait_script_returns_as_soon_as_the_address_is_assigned_and_matches_whole_addresses(self):
        found = self.run_wait('echo 3: tailscale0 inet 100.89.165.104/32 scope global')
        self.assertEqual(0, found.returncode)
        self.assertIn('is assigned', found.stdout)
        prefix = self.run_wait('echo 3: tailscale0 inet 100.89.165.1045/32')
        self.assertIn('WARNING', prefix.stdout)

    def test_the_dropin_orders_docker_after_tailscale_and_cannot_fail_docker(self):
        text = '\n'.join(l for l in self.dropin.read_text().splitlines() if not l.startswith('#'))
        self.assertIn('After=tailscaled.service', text)
        self.assertIn('Wants=tailscaled.service', text)
        self.assertNotIn('Requires=', text)
        self.assertRegex(text, r'(?m)^ExecStartPre=-/opt/jud-ci/agent-loops/a-series-hosting/boot/wait-for-tailscale\.sh$')

    def test_the_wait_script_has_a_bounded_timeout_default_of_120_seconds_and_the_right_address(self):
        text = self.wait.read_text()
        self.assertIn('JUD_WAIT_TIMEOUT:-120', text)
        self.assertIn('100.89.165.104', text)

    def test_stack_check_units_alert_on_failure_and_reference_installed_paths(self):
        service = (BASE / 'stack-check/jud-stack-check.service').read_text()
        timer = (BASE / 'stack-check/jud-stack-check.timer').read_text()
        self.assertIn('OnFailure=jud-host-alert@%n.service', service)
        self.assertIn('OnBootSec=2min', timer)
        self.assertIn('OnUnitActiveSec=5min', timer)
        self.assertIn('Unit=jud-stack-check.service', timer)
        installer = (BASE / 'install-hosting.sh').read_text()
        for path in re.findall(r'/opt/jud-ci/agent-loops/a-series-hosting/([\w./-]+)', service + self.dropin.read_text()):
            self.assertTrue((BASE / path).exists(), path)
            self.assertIn('"$here/%s"' % path, installer, path)
        for needed in ('stack-check/jud-stack-check.service', 'stack-check/jud-stack-check.timer', 'boot/10-jud-wait-tailscale.conf',
                       '"$ci/ports.json"', '/etc/systemd/system/docker.service.d', 'enable --now jud-image-retention.timer jud-host-cleanup.timer jud-disk-check.timer jud-stack-check.timer'):
            self.assertIn(needed, installer, needed)

    def test_the_installer_never_restarts_docker_for_the_boot_dropin(self):
        text = (BASE / 'install-hosting.sh').read_text()
        after_dropin = text.split('docker.service.d/10-jud-wait-tailscale.conf', 1)[1]
        self.assertNotIn('systemctl restart docker', after_dropin)
        self.assertNotIn('systemctl reload docker', after_dropin)

    def test_stack_check_never_creates_removes_or_prunes(self):
        code = (BASE / 'stack-check/stack-check.py').read_text()
        body = code.split('"""', 2)[2]
        for banned in ("'rm'", "'run'", "'create'", "'prune'", "'compose'", "'restart'", "'stop'", "'kill'"):
            self.assertNotIn(banned, body)
        self.assertEqual(1, body.count("['docker', 'start'"))

    def test_the_alert_has_a_hint_for_the_stack_check(self):
        self.assertIn('jud-stack-check.service', (BASE / 'alert/host-alert.py').read_text())


if __name__ == '__main__':
    unittest.main()
