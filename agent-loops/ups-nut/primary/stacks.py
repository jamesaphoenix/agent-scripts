#!/usr/bin/env python3
"""Ordered stop of the application stacks before a UPS power-off, and their restart afterwards.

Docker runs with live-restore here, so at power-off the daemon does not stop containers: systemd
kills them all at once. This stops them first, in order, each with its own stop signal and grace
period (`docker stop` without -t honours the compose stop_grace_period):

    ingress    tunnels: Cloudflare sees the origin leave at once and serves from the Hetzner standby
    app        APIs, MCP servers and workers
    support    Redis, Cloud SQL proxies, model servers
    data       the staging Postgres containers
    telemetry  the collector, last, so it can flush what the others sent

What belongs to which phase comes from plan files, one per project, in /etc/jud/ups-shutdown.d:

    {"version": 1, "project": "octospark",
     "phases": {"ingress": ["jud-octospark-*-tunnel"], "app": ["octospark-*-api-*"]}}

Patterns are fnmatch globs on container names. Only running containers are stopped. Running
containers no plan mentions are left to systemd and listed as `unplanned`.

Every container is recorded in /var/lib/jud-ups/stopped.json BEFORE it is stopped. `docker stop`
marks a container as stopped by hand, so Docker would not bring the `unless-stopped` tunnels back
at boot: `resume` (jud-ups-resume.service, after Docker at boot) starts every recorded container
that is not running, in reverse phase order, then archives the record.

  stacks.py plan               show what would be stopped, by phase
  stacks.py stop [--dry-run]   stop (or only print)
  stacks.py resume             start what the last stop recorded
"""
import argparse
import concurrent.futures
import fnmatch
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PHASES = ('ingress', 'app', 'support', 'data', 'telemetry')
PLAN_DIR = Path('/etc/jud/ups-shutdown.d')
STATE_DIR = Path('/var/lib/jud-ups')
PHASE_TIMEOUT = 100          # seconds a whole phase may take before the next one starts
DOCKER_WAIT = 180            # seconds resume waits for the Docker daemon after boot


def load_plans(plan_dir):
    """Merge every *.json plan into {phase: [(pattern, project)]}. Invalid files are reported."""
    merged = {phase: [] for phase in PHASES}
    problems = []
    for path in sorted(Path(plan_dir).glob('*.json')):
        try:
            plan = json.loads(path.read_text())
            if plan.get('version') != 1 or not isinstance(plan.get('phases'), dict):
                raise ValueError('needs "version": 1 and a "phases" object')
            project = str(plan.get('project') or path.stem)
            for phase, patterns in plan['phases'].items():
                if phase not in PHASES:
                    raise ValueError('unknown phase %r (use %s)' % (phase, ', '.join(PHASES)))
                if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
                    raise ValueError('phase %r must be a list of name patterns' % phase)
                merged[phase].extend((pattern, project) for pattern in patterns)
        except (OSError, ValueError) as error:
            problems.append('%s: %s' % (path.name, error))
    return merged, problems


def assign(running, plans):
    """Map running containers to phases. A container belongs to the FIRST phase that matches it.
    Returns ({phase: [container]}, [unplanned container])."""
    by_phase = {phase: [] for phase in PHASES}
    unplanned = []
    for container in running:
        for phase in PHASES:
            if any(fnmatch.fnmatchcase(container['name'], pattern) for pattern, _ in plans[phase]):
                by_phase[phase].append(container)
                break
        else:
            unplanned.append(container)
    return by_phase, unplanned


class Docker:
    def running(self):
        out = subprocess.run(['docker', 'ps', '--no-trunc', '--format', '{{.ID}} {{.Names}}'],
                             capture_output=True, text=True, timeout=60)
        if out.returncode:
            raise RuntimeError('docker ps failed: %s' % out.stderr.strip()[:200])
        return [dict(zip(('id', 'name'), line.split(None, 1))) for line in out.stdout.splitlines() if line.strip()]

    def stop(self, container_id, timeout):
        try:
            return subprocess.run(['docker', 'stop', container_id], capture_output=True, timeout=timeout).returncode == 0
        except subprocess.TimeoutExpired:
            return False

    def is_running(self, container_id):
        out = subprocess.run(['docker', 'inspect', '--format', '{{.State.Running}}', container_id],
                             capture_output=True, text=True, timeout=30)
        return None if out.returncode else out.stdout.strip() == 'true'

    def start(self, container_id):
        return subprocess.run(['docker', 'start', container_id], capture_output=True, timeout=120).returncode == 0

    def ready(self):
        return subprocess.run(['docker', 'info'], capture_output=True, timeout=30).returncode == 0


def write_state(state_dir, record):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    temporary = state_dir / 'stopped.json.tmp'
    with open(temporary, 'w') as handle:
        json.dump(record, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, state_dir / 'stopped.json')


def stop(docker, plans, state_dir, dry_run=False, out=print, phase_timeout=PHASE_TIMEOUT):
    by_phase, unplanned = assign(docker.running(), plans)
    total = sum(len(v) for v in by_phase.values())
    out('%s %d container(s) in %d phase(s)' % ('would stop' if dry_run else 'stopping', total,
                                              sum(1 for v in by_phase.values() if v)))
    record = {'version': 1, 'started': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'containers': []}
    failed = []
    for phase in PHASES:
        containers = by_phase[phase]
        if not containers:
            continue
        names = ', '.join(sorted(c['name'] for c in containers))
        if dry_run:
            out('%s: would stop %s' % (phase, names))
            continue
        # Record first: if power dies mid-phase, resume still knows what to start.
        record['containers'].extend({'id': c['id'], 'name': c['name'], 'phase': phase} for c in containers)
        write_state(state_dir, record)
        began = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(containers)) as pool:
            results = list(pool.map(lambda c: docker.stop(c['id'], phase_timeout), containers))
        bad = sorted(c['name'] for c, ok in zip(containers, results) if not ok)
        failed.extend(bad)
        out('%s: stopped %s in %.0fs%s' % (phase, names, time.monotonic() - began,
                                          ' (FAILED: %s)' % ', '.join(bad) if bad else ''))
    if unplanned:
        out('unplanned (left to systemd at power-off): %s' % ', '.join(sorted(c['name'] for c in unplanned)))
    return failed


def resume(docker, state_dir, out=print, wait=DOCKER_WAIT, sleep=time.sleep):
    state_dir = Path(state_dir)
    path = state_dir / 'stopped.json'
    try:
        record = json.loads(path.read_text())
        containers = list(record['containers'])
    except FileNotFoundError:
        out('nothing to resume')
        return []
    except (OSError, ValueError, KeyError, TypeError) as error:
        out('cannot read %s: %s' % (path, error))
        return ['state file']
    waited = 0
    while not docker.ready():
        if waited >= wait:
            out('Docker is not ready after %ds; leaving the record for the next attempt' % wait)
            return ['docker']
        sleep(5)
        waited += 5
    order = {phase: index for index, phase in enumerate(reversed(PHASES))}
    failed = []
    for container in sorted(containers, key=lambda c: order.get(c.get('phase'), len(PHASES))):
        state = docker.is_running(container['id'])
        if state is None:
            out('%s: no longer exists (replaced by a deploy), skipped' % container['name'])
        elif state:
            out('%s: already running' % container['name'])
        elif docker.start(container['id']):
            out('%s: started' % container['name'])
        else:
            out('%s: START FAILED' % container['name'])
            failed.append(container['name'])
    if not failed:
        os.replace(path, state_dir / 'stopped.last.json')
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=(__doc__ or "").split('\n')[0])
    parser.add_argument('command', choices=('plan', 'stop', 'resume'))
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--plan-dir', default=str(PLAN_DIR))
    parser.add_argument('--state-dir', default=str(STATE_DIR))
    args = parser.parse_args(argv)
    docker = Docker()
    try:
        if args.command == 'resume':
            return 1 if resume(docker, args.state_dir) else 0
        plans, problems = load_plans(args.plan_dir)
        for problem in problems:
            print('PLAN ERROR %s' % problem)
        if not any(plans.values()):
            print('no plans in %s: nothing is stopped in order' % args.plan_dir)
        failed = stop(docker, plans, args.state_dir, dry_run=args.dry_run or args.command == 'plan')
        return 1 if failed or problems else 0
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as error:
        print('ERROR %s' % error)
        return 1


if __name__ == '__main__':
    sys.exit(main())
