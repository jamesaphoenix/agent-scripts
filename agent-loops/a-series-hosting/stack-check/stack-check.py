#!/usr/bin/env python3
"""Checks that the expected stacks are running and healthy on the hosting box. Exits 1 (so the
OnFailure= alert unit fires) only when a failure has been seen on two consecutive runs.

Inspect only: `docker ps`/`docker inspect` and loopback HTTP. It never creates, removes or
recreates containers, never runs compose and never prunes. The one self-heal is `docker start`
on a container that Docker failed to START at boot because the Tailscale address was not yet
assigned. A container is started only when ALL of these hold:
  - it is the newest container of its component (older stopped releases are rollback targets);
  - its restart policy is `always` or `unless-stopped`;
  - it is not running (and not restarting or paused);
  - its State.Error contains one of HEAL_ERRORS (bind address not yet available, nothing else);
  - it has not already been started by this check during this boot (once per container per boot).
Anything else that is down is reported, not started.

Skips (exit 0) while /srv/jud/deploy.host.lock is held or the stack-check-disabled flag exists.
  stack-check.py             normal run
  stack-check.py --dry-run   print what it sees and would do; start nothing, write no state
"""
import argparse
import fcntl
import fnmatch
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCK = '/srv/jud/deploy.host.lock'
DISABLED = '/srv/jud/maintenance/stack-check-disabled'
RESTART_POLICIES = ('always', 'unless-stopped')
# Exact allow-list of State.Error substrings that justify a start. Deliberately only the case
# where the published (Tailscale) address did not exist yet when Docker started the container.
# "address already in use" is NOT here: a port clash will not fix itself and needs a human.
HEAL_ERRORS = ('cannot assign requested address',)
MAX_HEALS_PER_BOOT = 1


class Docker:
    def inspect_all(self):
        ids = subprocess.run(['docker', 'ps', '-aq', '--no-trunc'], capture_output=True, text=True, timeout=60)
        if ids.returncode:
            raise RuntimeError('docker ps failed (is the daemon running?)')
        names = ids.stdout.split()
        if not names:
            return []
        out = subprocess.run(['docker', 'inspect'] + names, capture_output=True, text=True, timeout=120)
        if out.returncode and not out.stdout.strip():
            raise RuntimeError('docker inspect failed')
        return json.loads(out.stdout)

    def start(self, container_id):
        result = subprocess.run(['docker', 'start', container_id], capture_output=True, text=True, timeout=120)
        return result.returncode == 0


def http_get(url, timeout=5):
    """Return the HTTP status, or a short string describing the connection failure."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        return status
    except (urllib.error.URLError, OSError, ValueError) as error:
        return 'unreachable (%s)' % type(error).__name__


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return 'unknown'


def lock_held(path=LOCK):
    """True when another process holds the deploy lock. A missing lock file means not held."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def select(containers, component):
    """The newest container matching a component, or None."""
    matches = []
    for c in containers:
        labels = (c.get('Config') or {}).get('Labels') or {}
        name = (c.get('Name') or '').lstrip('/')
        if 'name' in component and fnmatch.fnmatch(name, component['name']):
            matches.append(c)
        elif 'service' in component and labels.get('com.docker.compose.project') == component['project'] \
                and labels.get('com.docker.compose.service') == component['service']:
            matches.append(c)
    return max(matches, key=lambda c: c.get('Created', ''), default=None)


def label(component):
    return component['name'] if 'name' in component else '%s/%s' % (component['project'], component['service'])


def health_url(health, registry):
    for range_ in registry.get('ranges', []):
        for port, meta in range_.get('ports', {}).items():
            if meta.get('project') == health['project'] and meta.get('name') == health['name']:
                return 'http://127.0.0.1:%s%s' % (port, health['path'])
    raise ValueError('health port for %s/%s is not in ports.json' % (health['project'], health['name']))


def evaluate(config, registry, containers, probe, heal_counts):
    """Pure decision step. Returns (failures, actions, notes). 'actions' are container ids to start."""
    failures, actions, notes = [], [], []
    for stack, spec in config['stacks'].items():
        for component in spec['components']:
            where = '%s %s' % (stack, label(component))
            current = select(containers, component)
            if current is None:
                failures.append((where + ' container', 'no container found'))
                continue
            state = current.get('State') or {}
            running = bool(state.get('Running')) and not state.get('Restarting')
            if not running:
                policy = ((current.get('HostConfig') or {}).get('RestartPolicy') or {}).get('Name', '')
                error = (state.get('Error') or '').lower()
                status = state.get('Status', 'unknown')
                cid = current.get('Id', '')
                can_heal = (policy in RESTART_POLICIES and status not in ('running', 'restarting', 'paused')
                            and any(e in error for e in HEAL_ERRORS) and heal_counts.get(cid, 0) < MAX_HEALS_PER_BOOT)
                if can_heal:
                    actions.append((cid, where))
                    notes.append('%s: bind address was not available at start; will docker start once' % where)
                else:
                    reason = 'not running (%s, restart policy %s)' % (status, policy or 'none')
                    if any(e in error for e in HEAL_ERRORS):
                        reason += ', start failed on a missing address and the one start this boot was used or is not allowed'
                    failures.append((where + ' container', reason))
                    continue
            if 'health' in component:
                url = health_url(component['health'], registry)
                result = probe(url)
                if result != 200 and not (isinstance(result, int) and 200 <= result < 300):
                    failures.append((where + ' health', '%s answered %s' % (url, result)))
    return failures, actions, notes


def main(argv=None, *, docker=None, probe=http_get, lock=lock_held, now=time.time):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dry-run', '--report', dest='dry_run', action='store_true',
                        help='print what is seen and what would be done; start nothing, write no state')
    parser.add_argument('--config', type=Path, default=HERE / 'stack-check.json')
    parser.add_argument('--ports', type=Path, default=HERE.parent.parent / 'a-series-ci' / 'ports.json')
    parser.add_argument('--state', type=Path, default=Path('/var/lib/jud-stack-check/state.json'))
    parser.add_argument('--lock', default=LOCK)
    parser.add_argument('--disabled-flag', default=DISABLED)
    args = parser.parse_args(argv)
    docker = docker or Docker()
    if os.path.exists(args.disabled_flag):
        print('stack-check: skipped, disabled by %s' % args.disabled_flag)
        return 0
    if lock(args.lock):
        print('stack-check: skipped, a deploy holds %s' % args.lock)
        return 0
    config, registry = load_json(args.config), load_json(args.ports)
    if config is None or registry is None:
        print('stack-check: cannot read %s or %s' % (args.config, args.ports), file=sys.stderr)
        return 1
    state = load_json(args.state, {})
    this_boot = boot_id()
    heals = state.get('heals', {}) if state.get('boot_id') == this_boot else {}
    try:
        containers = docker.inspect_all()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
        containers, failures = [], [('docker daemon', str(error))]
        actions, notes = [], []
    else:
        failures, actions, notes = evaluate(config, registry, containers, probe, heals)
    for line in notes:
        print('stack-check: ' + line)
    after_heal = []
    for cid, where in actions:
        if args.dry_run:
            print('stack-check: DRY RUN would docker start %s (%s)' % (cid[:12], where))
            continue
        heals[cid] = heals.get(cid, 0) + 1
        ok = docker.start(cid)
        print('stack-check: docker start %s (%s): %s' % (cid[:12], where, 'ok' if ok else 'failed'))
        if not ok:
            failures.append((where + ' container', 'docker start failed'))
    if not args.dry_run and actions:
        # Recheck what we started so a successful heal does not count as a failure.
        try:
            failures, _, _ = evaluate(config, registry, docker.inspect_all(), probe, heals)
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError):
            pass
    keys = sorted(k for k, _ in failures)
    previous = set(state.get('failing', []))
    confirmed = [(k, d) for k, d in failures if k in previous]
    for key, detail in failures:
        print('stack-check: %s %s: %s' % ('FAIL' if key in previous else 'pending (first sighting)', key, detail))
    if not failures:
        print('stack-check: ok, all expected components running and healthy')
    if args.dry_run:
        print('stack-check: dry run, nothing started, no state written')
        return 0
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(json.dumps({'boot_id': this_boot, 'heals': heals, 'failing': keys, 'updated': now()}))
    if confirmed:
        print('stack-check: FAILED twice in a row: ' + '; '.join('%s (%s)' % c for c in confirmed))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
