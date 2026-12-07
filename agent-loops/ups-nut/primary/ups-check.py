#!/usr/bin/env python3
"""Health check for the UPS chain on the primary. Exits 1 (the OnFailure= alert emails) only when
a problem is seen on two consecutive runs, so a restart or a deploy does not page.

Checks: the driver, upsd and upsmon units are active; the UPS answers with fresh data; upsd is
listening on the Tailscale address the secondaries use; every expected secondary is connected;
the battery is not flagged for replacement; no dry-run flag or stale power-down flag is left
behind. Being on battery is not a failure, and neither are the secondaries being off during a
cut or until the outlet cycle that follows it: that is the shutdown path's job.

One self-heal: if the Tailscale address exists but upsd is not listening on it (it was not there
when upsd started at boot), restart nut-server. upsmon reconnects by itself.

  ups-check.py             normal run
  ups-check.py --report    print everything it sees; change nothing, write no state
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SETTINGS = Path('/etc/nut/jud-ups.env')
STATE = Path('/var/lib/jud-ups/check.json')
DRY_RUN_FLAG = Path('/etc/nut/jud-ups-dry-run')
KILLPOWER = Path('/etc/killpower')
SECONDARIES_OFF = Path('/var/lib/jud-ups/events/secondaries-shutdown')


def settings(text):
    """Parse the KEY=value settings file (values may be double quoted)."""
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            result[key.strip()] = value.strip().strip('"')
    return result


def secondaries(value):
    return dict(entry.split('=', 1) for entry in value.split() if '=' in entry)


def run(command, timeout=30):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout, result.stderr
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, '', str(error)


def parse_upsc(text):
    return dict(line.split(': ', 1) for line in text.splitlines() if ': ' in line)


def evaluate(units, upsc, clients, listeners, addresses, config, dry_run_flag, killpower, secondaries_off=False):
    """Pure decision: returns (problems, heal) from what was observed."""
    problems = []
    heal = False
    for unit, state in units.items():
        if state != 'active':
            problems.append('%s is %s' % (unit, state or 'unknown'))
    code, variables, error = upsc
    if code:
        problems.append('the UPS does not answer (%s)' % (error.strip().splitlines() or ['no data'])[-1][:120])
    else:
        status = variables.get('ups.status', '').split()
        if not {'OL', 'OB'} & set(status):
            problems.append('unexpected UPS status %r' % ' '.join(status))
        if 'RB' in status:
            problems.append('the UPS asks for a battery replacement')
    primary = config.get('PRIMARY_ADDRESS', '')
    if primary and primary not in listeners:
        if primary in addresses:
            heal = True
            problems.append('upsd was not listening on %s (restarting nut-server)' % primary)
        else:
            problems.append('the Tailscale address %s is not assigned, secondaries cannot connect' % primary)
    on_battery = not code and 'OB' in variables.get('ups.status', '').split()
    # During a cut the secondaries shut themselves down on purpose, and stay off until the outlet cycle.
    if not code and not on_battery and not secondaries_off:
        for name, address in sorted(secondaries(config.get('SECONDARIES', '')).items()):
            if address not in clients:
                problems.append('secondary %s (%s) is not connected to upsd' % (name, address))
    if not code:
        if not {'127.0.0.1', '::1'} & set(clients):
            problems.append('the local upsmon is not connected to upsd')
    if dry_run_flag:
        problems.append('%s exists: a real outage would NOT shut anything down' % DRY_RUN_FLAG)
    if killpower:
        problems.append('%s exists: the next reboot would power-cycle the UPS' % KILLPOWER)
    return problems, heal


def observe(config):
    name = config.get('UPS_NAME', 'eaton')
    units = {}
    for unit in ('nut-driver@%s.service' % name, 'nut-server.service', 'nut-monitor.service'):
        units[unit] = run(['systemctl', 'is-active', unit])[1].strip()
    code, out, error = run(['upsc', '%s@localhost' % name])
    upsc = (code or (0 if 'ups.status' in out else 1), parse_upsc(out), error or out)
    clients = run(['upsc', '-c', '%s@localhost' % name])[1].split()
    port = config.get('PRIMARY_PORT', '3493')
    listeners = [line.split()[3].rsplit(':', 1)[0].split('%')[0].strip('[]')
                 for line in run(['ss', '-ltnH', 'sport = :%s' % port])[1].splitlines() if len(line.split()) > 3]
    addresses = [part.split('/')[0] for line in run(['ip', '-4', '-o', 'addr', 'show'])[1].splitlines()
                 for part in line.split()[3:4]]
    return units, upsc, clients, listeners, addresses


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', action='store_true')
    args = parser.parse_args(argv)
    try:
        config = settings(SETTINGS.read_text())
    except OSError:
        print('cannot read %s' % SETTINGS)
        return 1
    units, upsc, clients, listeners, addresses = observe(config)
    problems, heal = evaluate(units, upsc, clients, listeners, addresses, config,
                              DRY_RUN_FLAG.exists(), KILLPOWER.exists(), SECONDARIES_OFF.exists())
    if args.report:
        variables = upsc[1]
        print('status=%s charge=%s%% runtime=%ss load=%s%%' % tuple(
            variables.get(k, '?') for k in ('ups.status', 'battery.charge', 'battery.runtime', 'ups.load')))
        print('clients=%s listeners=%s' % (','.join(clients) or '-', ','.join(listeners) or '-'))
        print('\n'.join('PROBLEM ' + p for p in problems) or 'ok')
        return 1 if problems else 0
    if heal:
        run(['systemctl', 'restart', 'nut-server.service'], timeout=90)
    try:
        previous = json.loads(STATE.read_text()).get('problems', [])
    except (OSError, ValueError):
        previous = []
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({'problems': problems}))
    for problem in problems:
        print('PROBLEM ' + problem)
    if problems and previous:
        return 1
    print('ok' if not problems else 'first failing run: alerting only if the next run fails too')
    return 0


if __name__ == '__main__':
    sys.exit(main())
