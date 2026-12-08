import importlib.util
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'agent-loops/ups-nut'


def sources():
    return [p for p in BASE.rglob('*') if p.is_file() and '__pycache__' not in p.parts]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stacks = load(BASE / 'primary/stacks.py', 'ups_stacks')
check = load(BASE / 'primary/ups-check.py', 'ups_check')
notify = load(BASE / 'primary/ups-notify.py', 'ups_notify')
SETTINGS = check.settings((BASE / 'settings.env').read_text())

HOSTING = ['jud-octospark-prod-tunnel', 'jud-trace-learn-staging-tunnel', 'octospark-prod-api-1',
           'octospark-prod-worker-1', 'octospark-prod-redis-1', 'octospark-staging-data-postgres-1',
           'trace-learn-prod-api-1', 'trace-learn-prod-cloudsql-proxy-1', 'trace-learn-staging-data-postgres-1',
           'jud-host-otel']
PLANS = {
    'octospark.json': {'version': 1, 'project': 'octospark', 'phases': {
        'ingress': ['jud-octospark-*-tunnel'], 'app': ['octospark-*-api-*', 'octospark-*-worker-*'],
        'support': ['octospark-*-redis-*'], 'data': ['octospark-staging-data-postgres-*']}},
    'trace-learn.json': {'version': 1, 'project': 'trace-learn', 'phases': {
        'ingress': ['jud-trace-learn-*-tunnel'], 'app': ['trace-learn-*-api-*'],
        'support': ['trace-learn-*-cloudsql-proxy-*'], 'data': ['trace-learn-staging-data-postgres-*']}},
    'host.json': json.loads((BASE / 'primary/host.json').read_text()),
}


class FakeDocker:
    def __init__(self, names, down=(), gone=(), ready_after=0, fail_start=()):
        self.containers = [{'id': 'id-' + n, 'name': n} for n in names]
        self.events = []
        self.down, self.gone, self.fail_start = set(down), set(gone), set(fail_start)
        self.ready_after = ready_after

    def running(self):
        return list(self.containers)

    def stop(self, container_id, timeout):
        self.events.append(('stop', container_id[3:]))
        return True

    def is_running(self, container_id):
        name = container_id[3:]
        return None if name in self.gone else name not in self.down

    def start(self, container_id):
        self.events.append(('start', container_id[3:]))
        return container_id[3:] not in self.fail_start

    def ready(self):
        self.ready_after -= 1
        return self.ready_after < 0


def plans(tmp, extra=None):
    for name, plan in {**PLANS, **(extra or {})}.items():
        (Path(tmp) / name).write_text(plan if isinstance(plan, str) else json.dumps(plan))
    return stacks.load_plans(tmp)


class Stop(unittest.TestCase):
    def test_phases_run_in_order_and_every_hosting_container_is_planned(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            merged, problems = plans(tmp)
            self.assertEqual([], problems)
            docker = FakeDocker(HOSTING)
            lines = []
            self.assertEqual([], stacks.stop(docker, merged, state, out=lines.append))
            stopped = [name for _, name in docker.events]
            self.assertEqual(sorted(HOSTING), sorted(stopped))
            phase_of = {c['name']: c['phase'] for c in json.loads((Path(state) / 'stopped.json').read_text())['containers']}
            order = [stacks.PHASES.index(phase_of[name]) for name in stopped]
            self.assertEqual(sorted(order), order)
            self.assertEqual('ingress', phase_of['jud-octospark-prod-tunnel'])
            self.assertEqual('data', phase_of['octospark-staging-data-postgres-1'])
            self.assertEqual('telemetry', phase_of['jud-host-otel'])
            self.assertFalse(any('unplanned' in line for line in lines))

    def test_tunnels_stop_before_apps_and_databases_after_them(self):
        self.assertLess(stacks.PHASES.index('ingress'), stacks.PHASES.index('app'))
        self.assertLess(stacks.PHASES.index('app'), stacks.PHASES.index('data'))
        self.assertEqual('telemetry', stacks.PHASES[-1])

    def test_dry_run_stops_nothing_and_writes_no_state(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            merged, _ = plans(tmp)
            docker = FakeDocker(HOSTING)
            stacks.stop(docker, merged, state, dry_run=True, out=lambda line: None)
            self.assertEqual([], docker.events)
            self.assertEqual([], list(Path(state).iterdir()))

    def test_unplanned_containers_are_reported_and_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state:
            merged, _ = plans(tmp)
            docker = FakeDocker(HOSTING + ['someone-elses-container'])
            lines = []
            stacks.stop(docker, merged, state, out=lines.append)
            self.assertNotIn(('stop', 'someone-elses-container'), docker.events)
            self.assertTrue(any('unplanned' in line and 'someone-elses-container' in line for line in lines))

    def test_a_broken_plan_is_reported_and_the_others_still_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            merged, problems = plans(tmp, {'bad.json': '{not json', 'phase.json': {'version': 1, 'phases': {'later': ['x']}}})
            self.assertEqual(2, len(problems))
            self.assertTrue(merged['ingress'])


class Resume(unittest.TestCase):
    def record(self, state):
        stacks.write_state(state, {'version': 1, 'containers': [
            {'id': 'id-tunnel', 'name': 'tunnel', 'phase': 'ingress'},
            {'id': 'id-api', 'name': 'api', 'phase': 'app'},
            {'id': 'id-postgres', 'name': 'postgres', 'phase': 'data'},
            {'id': 'id-old', 'name': 'old', 'phase': 'app'}]})

    def test_starts_only_what_is_down_in_reverse_order_and_archives_the_record(self):
        with tempfile.TemporaryDirectory() as state:
            self.record(state)
            docker = FakeDocker([], down={'tunnel', 'postgres'}, gone={'old'})
            self.assertEqual([], stacks.resume(docker, state, out=lambda line: None))
            self.assertEqual([('start', 'postgres'), ('start', 'tunnel')], docker.events)
            self.assertFalse((Path(state) / 'stopped.json').exists())
            self.assertTrue((Path(state) / 'stopped.last.json').exists())

    def test_a_failed_start_keeps_the_record_for_another_attempt(self):
        with tempfile.TemporaryDirectory() as state:
            self.record(state)
            docker = FakeDocker([], down={'tunnel'}, fail_start={'tunnel'})
            self.assertEqual(['tunnel'], stacks.resume(docker, state, out=lambda line: None))
            self.assertTrue((Path(state) / 'stopped.json').exists())

    def test_waits_for_docker_and_gives_up_without_losing_the_record(self):
        with tempfile.TemporaryDirectory() as state:
            self.record(state)
            docker = FakeDocker([], down={'tunnel'}, ready_after=2)
            self.assertEqual([], stacks.resume(docker, state, out=lambda line: None, sleep=lambda s: None))
            self.record(state)
            never = FakeDocker([], ready_after=10 ** 6)
            self.assertEqual(['docker'], stacks.resume(never, state, out=lambda line: None, wait=10, sleep=lambda s: None))
            self.assertTrue((Path(state) / 'stopped.json').exists())

    def test_nothing_recorded_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as state:
            self.assertEqual([], stacks.resume(FakeDocker([]), state, out=lambda line: None))


class Check(unittest.TestCase):
    UNITS = {'nut-driver@eaton.service': 'active', 'nut-server.service': 'active', 'nut-monitor.service': 'active'}
    CLIENTS = ['127.0.0.1', '100.124.34.45', '100.77.197.1']
    LISTEN = ['127.0.0.1', '100.89.165.104']

    def evaluate(self, **changes):
        values = dict(units=self.UNITS, upsc=(0, {'ups.status': 'OL CHRG'}, ''), clients=self.CLIENTS,
                      listeners=self.LISTEN, addresses=['192.168.68.51', '100.89.165.104'], config=SETTINGS,
                      dry_run_flag=False, killpower=False)
        values.update(changes)
        return check.evaluate(**values)

    def test_healthy_and_on_battery_are_both_fine(self):
        self.assertEqual(([], False), self.evaluate())
        self.assertEqual(([], False), self.evaluate(upsc=(0, {'ups.status': 'OB DISCHRG'}, '')))

    def test_every_secondary_in_the_settings_must_be_connected(self):
        self.assertEqual({'ci': '100.124.34.45', 'mac-studio': '100.77.197.1'}, check.secondaries(SETTINGS['SECONDARIES']))
        problems, _ = self.evaluate(clients=['127.0.0.1', '100.124.34.45'])
        self.assertEqual(1, len(problems))
        self.assertIn('mac-studio', problems[0])

    def test_missing_listener_heals_only_when_the_address_exists(self):
        problems, heal = self.evaluate(listeners=['127.0.0.1'])
        self.assertTrue(heal and problems)
        problems, heal = self.evaluate(listeners=['127.0.0.1'], addresses=['192.168.68.51'])
        self.assertFalse(heal)
        self.assertIn('not assigned', problems[0])

    def test_secondaries_being_off_is_expected_during_a_cut_and_until_the_outlet_cycle(self):
        alone = ['127.0.0.1']
        self.assertEqual(([], False), self.evaluate(clients=alone, upsc=(0, {'ups.status': 'OB DISCHRG'}, '')))
        self.assertEqual(([], False), self.evaluate(clients=alone, secondaries_off=True))
        self.assertEqual(2, len(self.evaluate(clients=alone)[0]))

    def test_leftover_flags_dead_units_silent_ups_and_bad_battery_are_problems(self):
        self.assertIn('NOT shut anything down', self.evaluate(dry_run_flag=True)[0][0])
        self.assertIn('power-cycle', self.evaluate(killpower=True)[0][0])
        self.assertIn('nut-monitor.service is inactive', self.evaluate(units={**self.UNITS, 'nut-monitor.service': 'inactive'})[0][0])
        self.assertIn('does not answer', self.evaluate(upsc=(1, {}, 'Error: Data stale'))[0][0])
        self.assertIn('battery replacement', self.evaluate(upsc=(0, {'ups.status': 'OL RB'}, ''))[0][0])


class Notify(unittest.TestCase):
    def test_one_mail_lists_every_queued_event_and_leads_with_the_latest(self):
        lines = ['2026-12-07T08:00:00Z\tonbatt\tUPS on battery', '2026-12-07T08:00:20Z\tonline\tUPS back on mains power']
        key, subject, text = notify.compose(lines, 'hosting')
        self.assertEqual('[hosting] UPS: UPS back on mains power', subject)
        self.assertIn('UPS on battery', text)
        self.assertEqual(key, notify.compose(lines, 'hosting')[0])
        with self.assertRaises(ValueError):
            notify.compose(['garbage'], 'hosting')


class Configuration(unittest.TestCase):
    def test_timings_fit_inside_systemds_final_stage_and_the_macs_ups_window(self):
        off, on = int(SETTINGS['UPS_OFF_DELAY_SECONDS']), int(SETTINGS['UPS_ON_DELAY_SECONDS'])
        wait = int(SETTINGS['PRIMARY_POWERCYCLE_WAIT'])
        self.assertGreaterEqual(on - off, 30, 'outlets must stay dead long enough for every machine to see AC loss')
        self.assertGreater(wait, off + 15, 'the reboot fallback must not fire before the outlet cut')
        self.assertLess(wait, 75, 'leave at least 15s for upsdrvctl retries inside systemd 90s final stage')
        # On the FSD path (when the Mac is still up at low battery or manual FSD), it halts in UPS
        # mode and keeps power for 300 s. The primary's shutdown sequence must finish inside that.
        self.assertLess(int(SETTINGS['SECONDARY_WAIT_SECONDS']) + 90 + off, 300)
        self.assertGreater(int(SETTINGS['POWEROFF_FAILSAFE_SECONDS']),
                           int(SETTINGS['STACK_STOP_TIMEOUT_SECONDS']) + int(SETTINGS['SECONDARY_WAIT_SECONDS']))
        self.assertGreaterEqual(int(SETTINGS['SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS']), 30)
        self.assertGreaterEqual(int(SETTINGS['MAINS_STABLE_RESTART_SECONDS']), 120, 'do not power-cycle on flapping mains')
        self.assertGreaterEqual(int(SETTINGS['UPS_LOW_BATTERY_PERCENT']), 15, 'the hosting box needs minutes to stop its stacks')

    def test_installers_render_the_policy_from_the_settings(self):
        primary = (BASE / 'primary/install-primary.sh').read_text()
        self.assertNotIn('onbatt-shutdown', primary, 'the hosting box must not shut down on a timer, only at low battery')
        for needle in ('AT ONLINE   * START-TIMER mains-restart $MAINS_STABLE_RESTART_SECONDS',
                       'AT ONBATT   * CANCEL-TIMER mains-restart', 'lowbatt = $UPS_LOW_BATTERY_PERCENT',
                       'AT ONBATT   * START-TIMER secondaries-down $((SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS + 20))',
                       'AT ONLINE   * CANCEL-TIMER secondaries-down', 'offdelay = $UPS_OFF_DELAY_SECONDS',
                       'ondelay = $UPS_ON_DELAY_SECONDS', 'POWEROFF_WAIT=$PRIMARY_POWERCYCLE_WAIT',
                       'SHUTDOWNCMD "/usr/local/sbin/jud-ups-shutdown"', 'LISTEN $PRIMARY_ADDRESS $PRIMARY_PORT',
                       'ALLOW_NOT_ALL_LISTENERS true', 'upsmon primary', 'upsmon secondary'):
            self.assertIn(needle, primary)
        for path in ('secondary-linux/install-secondary.sh', 'secondary-macos/install-launchd.sh'):
            text = (BASE / path).read_text()
            self.assertIn('MONITOR $UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT 1 upsmon_secondary $password secondary', text)
            self.assertIn('AT ONBATT * START-TIMER onbatt-shutdown $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS', text)
            self.assertIn('AT ONLINE * CANCEL-TIMER onbatt-shutdown', text)

    def test_no_password_is_committed_and_none_is_echoed(self):
        for path in sources():
            text = path.read_text()
            self.assertIsNone(re.search(r'password\s*=\s*[A-Za-z0-9]{12,}', text), path)
            self.assertIsNone(re.search(r'^\s*echo .*\$(password|UPSMON_\w+_PASSWORD)\b', text, re.M), path)

    def test_the_primary_restarts_only_after_stable_mains_with_a_secondary_still_off(self):
        text = (BASE / 'primary/jud-ups-event').read_text()
        self.assertEqual(1, text.count('upsmon -c fsd ||'))
        self.assertIn('if (( restart )); then', text)
        self.assertEqual(1, text.count('restart=1'))
        branch = text[text.index('  mains-restart)'):text.index('  lowbatt)')]
        self.assertIn('restart=1', branch)
        self.assertIn('if [[ ! -e "$marker" ]]; then', branch)
        self.assertIn('if [[ -n "$down" ]]; then', branch)

    def test_secondaries_shut_down_only_themselves_when_their_timer_fires(self):
        linux = (BASE / 'secondary-linux/jud-ups-event-secondary').read_text()
        self.assertIn('if [[ "$event" == onbatt-shutdown ]]; then', linux)
        self.assertEqual(1, linux.count('upsmon -c fsd ||'))
        mac = (BASE / 'secondary-macos/event.sh').read_text()
        self.assertIn('[[ "${1:-}" == onbatt-shutdown ]] && exec "$here/shutdown.sh"', mac)

    def test_dry_run_never_powers_off(self):
        for path, flag in (('primary/jud-ups-shutdown', '/etc/nut/jud-ups-dry-run'),
                           ('secondary-linux/jud-ups-shutdown-secondary', '/etc/nut/jud-ups-dry-run'),
                           ('secondary-macos/shutdown.sh', '$state/dry-run')):
            text = (BASE / path).read_text()
            self.assertIn(flag, text, path)
            self.assertLess(text.index('exit 0'), text.rindex('shutdown -h'), path)

    def test_shell_scripts_parse(self):
        scripts = [p for p in sources() if p.read_text().startswith('#!') and 'bash' in p.read_text().splitlines()[0]]
        self.assertGreaterEqual(len(scripts), 8)
        for script in scripts:
            self.assertEqual(0, subprocess.run(['bash', '-n', str(script)]).returncode, script)

    def test_the_mac_client_is_registered_for_the_studio(self):
        registry = json.loads((ROOT / 'launchd-tasks/registry.json').read_text())
        task = next(t for t in registry['tasks'] if t.get('id') == 'ups-nut')
        self.assertEqual(('mac-studio', 'com.jud.ups-nut', True), (task['machine'], task['launchdLabel'], task['enabled']))
        self.assertIn('com.jud.ups-nut', (BASE / 'secondary-macos/install-launchd.sh').read_text())


class EventScript(unittest.TestCase):
    script = BASE / 'primary/jud-ups-event'

    def run_event(self, event, tmp, *, now, ping_rc=0):
        tmp = Path(tmp)
        events = tmp / 'events'
        run_dir = tmp / 'run'
        bin_dir = tmp / 'bin'
        events.mkdir(exist_ok=True)
        run_dir.mkdir(exist_ok=True)
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'logger').write_text('#!/bin/sh\nexit 0\n')
        (bin_dir / 'ping').write_text('#!/bin/sh\nexit %d\n' % ping_rc)
        fsd_log = tmp / 'fsd.log'
        (bin_dir / 'upsmon').write_text('#!/bin/sh\necho "$*" >> "%s"\n' % fsd_log)
        for name in ('logger', 'ping', 'upsmon'):
            (bin_dir / name).chmod(0o755)
        env = {
            'PATH': '/usr/bin:/bin',
            'JUD_UPS_BIN_DIR': str(bin_dir),
            'JUD_UPS_EVENTS_DIR': str(events),
            'JUD_UPS_RUN_DIR': str(run_dir),
            'JUD_UPS_ENV_FILE': str(BASE / 'settings.env'),
            'JUD_UPS_DRY_RUN_FLAG': str(tmp / 'dry-run'),
            'JUD_UPS_NOW': str(now),
        }
        res = subprocess.run(['bash', str(self.script), event], env=env, capture_output=True, text=True)
        self.assertEqual(0, res.returncode, res.stderr)
        pending = (events / 'pending').read_text() if (events / 'pending').exists() else ''
        fsd = fsd_log.read_text() if fsd_log.exists() else ''
        return pending, fsd, run_dir

    def test_short_outage_does_not_mark_secondaries_or_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_event('onbatt', tmp, now=1000)
            self.run_event('online', tmp, now=1060)
            _, fsd, run_dir = self.run_event('mains-restart', tmp, now=1360, ping_rc=1)
            self.assertFalse((run_dir / 'jud-ups-secondaries-shutdown').exists())
            self.assertEqual('', fsd)

    def test_race_window_between_120s_and_140s_still_restarts_down_secondaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_event('onbatt', tmp, now=1000)
            # Mains returns at 125s: secondaries already shut down at 120s, before 140s timer fired.
            _, _, run_dir = self.run_event('online', tmp, now=1125)
            self.assertTrue((run_dir / 'jud-ups-secondaries-shutdown').exists())
            _, fsd, _ = self.run_event('mains-restart', tmp, now=1425, ping_rc=1)
            self.assertIn('-c fsd', fsd)

    def test_borderline_outage_where_secondaries_stayed_up_does_not_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_event('onbatt', tmp, now=1000)
            self.run_event('online', tmp, now=1110)
            _, fsd, _ = self.run_event('mains-restart', tmp, now=1410, ping_rc=0)
            self.assertEqual('', fsd)

    def test_nocomm_never_emails_and_commbad_respects_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            pending, _, _ = self.run_event('nocomm', tmp, now=1000)
            self.assertEqual('', pending)
            pending, _, _ = self.run_event('commbad', tmp, now=1120)
            self.assertEqual(1, len(pending.splitlines()))
            pending, _, _ = self.run_event('commbad', tmp, now=1500)
            self.assertEqual(1, len(pending.splitlines()), 'second commbad inside 30 min cooldown must not mail')
            pending, _, _ = self.run_event('commbad', tmp, now=3000)
            self.assertEqual(2, len(pending.splitlines()), 'commbad after cooldown may mail again')


if __name__ == '__main__':
    unittest.main()
