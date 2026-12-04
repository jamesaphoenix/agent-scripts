#!/usr/bin/env python3
"""Disk space check for an A Series box. Exits 1 when a filesystem is critical so that
systemd's OnFailure= alert unit fires; warnings are logged only.

A critical state alerts once, then again only after --realert-hours or after the state
has recovered and returned, so a full disk does not send mail every run."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def measure(path):
    usage = shutil.disk_usage(path)
    stat = os.statvfs(path)
    inode_pct = 0.0 if not stat.f_files else 100.0 * (stat.f_files - stat.f_ffree) / stat.f_files
    return {'path': path, 'used_pct': round(100.0 * usage.used / usage.total, 1),
            'free_gib': round(usage.free / 2**30, 1), 'inode_pct': round(inode_pct, 1)}


def level(sample, warn, critical, min_free_gib):
    worst = max(sample['used_pct'], sample['inode_pct'])
    if worst >= critical or sample['free_gib'] < min_free_gib:
        return 'critical'
    return 'warning' if worst >= warn else 'ok'


def should_alert(state, now, realert_seconds):
    """True when this critical run should raise: first time, or the last alert is old enough."""
    last = state.get('last_alert')
    return state.get('level') != 'critical' or last is None or now - last >= realert_seconds


def docker_summary():
    try:
        return subprocess.run(['docker', 'system', 'df'], capture_output=True, text=True, timeout=120).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path', action='append', help='filesystem to check (repeatable, default /)')
    parser.add_argument('--warn', type=float, default=75.0)
    parser.add_argument('--critical', type=float, default=85.0)
    parser.add_argument('--min-free-gib', type=float, default=50.0)
    parser.add_argument('--realert-hours', type=float, default=24.0)
    parser.add_argument('--state', type=Path, default=Path('/var/lib/jud-disk-check/state.json'))
    args = parser.parse_args(argv)
    samples = [measure(path) for path in (args.path or ['/'])]
    levels = [level(s, args.warn, args.critical, args.min_free_gib) for s in samples]
    worst = 'critical' if 'critical' in levels else 'warning' if 'warning' in levels else 'ok'
    try:
        state = json.loads(args.state.read_text())
    except (OSError, ValueError):
        state = {}
    now = time.time()
    alert = worst == 'critical' and should_alert(state, now, args.realert_hours * 3600)
    print(json.dumps({'level': worst, 'alert': alert, 'filesystems': samples}))
    if worst != 'ok':
        print(docker_summary())
    new_state = {'level': worst, 'last_alert': now if alert else state.get('last_alert') if worst == 'critical' else None}
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(json.dumps(new_state))
    return 1 if alert else 0


if __name__ == '__main__':
    sys.exit(main())
