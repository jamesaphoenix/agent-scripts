#!/usr/bin/env python3
"""Retire old, idle native OctoSpark deployments on the Mac Studio."""
import argparse
from collections import defaultdict
import concurrent.futures
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

RELEASE = re.compile(r'[0-9a-f]{12}-(prod|staging)-[0-9a-f]{8}')
ENVIRONMENTS = ('prod', 'staging')


def live_paths(root):
    paths = set()
    # Include cwd, mapped executables, open files and arguments of pending receivers.
    # The deploy controller invokes receive.py with a home-relative release path.
    prefixes = [str(root)]
    if root.is_relative_to(Path.home()):
        prefixes.append(str(root.relative_to(Path.home())))
    needle = re.compile('(?:' + '|'.join(map(re.escape, prefixes)) + r')/(' + RELEASE.pattern + r')(?=/|\s|$)')
    for cmd in (['/usr/sbin/lsof', '-nP', '-F', 'n'], ['/bin/ps', '-axww', '-o', 'command=']):
        output = subprocess.check_output(cmd, timeout=45).decode(errors='replace')
        paths.update(str(root / m[1]) for m in needle.finditer(output))
    docker = shutil.which('docker') or '/opt/homebrew/bin/docker'
    containers = subprocess.check_output([docker, 'ps', '-aq'], timeout=30, text=True).split()
    if containers:
        mounts = subprocess.check_output([docker, 'inspect', '--format', '{{json .Mounts}}', *containers],
                                         timeout=30, text=True)
        for line in mounts.splitlines():
            for mount in json.loads(line):
                if mount['Type'] == 'bind':
                    paths.add(str(Path(mount['Source']).resolve()))
    return paths


def plan(state, live_paths, now, keep=3, min_age_hours=24):
    if keep < 3 or min_age_hours < 0:
        raise ValueError('Expected at least three releases and a non-negative minimum age')
    root = state / 'releases'
    if root.resolve(strict=True) != root:
        raise ValueError('Release root must be a physical directory')
    entries = list(root.iterdir())
    retained = defaultdict(list)
    groups = defaultdict(list)
    for entry in entries:
        name = entry.name
        match = RELEASE.fullmatch(name)
        if not match or entry.is_symlink() or not entry.is_dir() or entry.stat().st_uid != os.getuid():
            retained[name].append('unmanaged')
            continue
        st = entry.stat()
        markers = [entry / part for part in ('source.json', 'receive.py', 'runtime.env', 'images.env')]
        if not all(p.is_file() and not p.is_symlink() for p in markers):
            retained[name].append('unrecognised')
            continue
        try:
            sha = json.loads(markers[0].read_text())['sha']
        except (OSError, ValueError, TypeError, KeyError):
            sha = None
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha) or sha[:12] != name[:12]:
            retained[name].append('unrecognised')
            continue
        # receive.py creates render-host only inside the deployment lock, after the
        # app dependencies are installed. Uploads happen before the lock and get a grace period.
        if (entry / 'render-host').is_file() and (entry / 'app/node_modules').is_dir():
            groups[match[1]].append((st.st_mtime_ns, name))
        else:
            newest = max(st.st_mtime, st.st_ctime, getattr(st, 'st_birthtime', 0),
                         *(p.stat().st_ctime for p in markers))
            if now - newest < min_age_hours * 3600:
                retained[name].append('recent incomplete install')
    for group in groups.values():
        names = [name for _, name in sorted(group, reverse=True)]
        for name in names[:keep]:
            retained[name].append('rollback')
    links = ['current-render', 'current-render-staging', 'current-media-prod', 'current-media-staging']
    pins = set()
    for key in links:
        link = state / key
        if not link.is_symlink():
            raise ValueError('Missing live release link: ' + key)
        pins.add(link.resolve(strict=True))
    current = [state / f'release-{env}.json' for env in ENVIRONMENTS]
    historical = list(state.glob('database-checkpoints/*/release-*.json'))
    for receipt in current + historical:
        proof = json.loads(receipt.read_text())
        for key in ('release', 'renderRelease'):
            if key == 'release' or key in proof:
                path = Path(proof[key])
                if path.parent != root or not RELEASE.fullmatch(path.name):
                    raise ValueError('Invalid release reference in ' + str(receipt))
                if receipt in current and path not in entries:
                    raise ValueError('Missing release referenced by ' + receipt.name)
                if path in entries:
                    pins.add(path)
    for link in state.glob('current-*'):
        if link.is_symlink():
            pins.add(link.resolve(strict=True))
    for path in pins:
        if path.parent != root or path not in entries:
            raise ValueError('Unexpected current release target: ' + str(path))
        retained[path.name].append('pinned')
    for text in live_paths:
        path = Path(text)
        if path == root or path in root.parents:
            raise ValueError('A container mounts the release root or an ancestor')
        if path.is_relative_to(root):
            retained[path.relative_to(root).parts[0]].append('in-use')
    return sorted(p for p in entries if p.name not in retained), dict(sorted(retained.items()))


def run(state, apply, keep=3, min_age_hours=24):
    if state != state.resolve(strict=True) or (state / 'deploy.lock').is_symlink():
        raise ValueError('State and lock must be physical paths')
    result = {'apply': apply, 'state': str(state)}
    root = state / 'releases'
    pending = state / 'prune-pending'
    with (state / 'prune.lock').open('a') as pruner:
        try:
            fcntl.flock(pruner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**result, 'skipped': 'already pruning'}
        with (state / 'deploy.lock').open('r+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {**result, 'skipped': 'deployment in progress'}
            candidates, retained = plan(state, live_paths(root), time.time(), keep, min_age_hours)
            result.update(candidates=[p.name for p in candidates], retained=retained)
            if not apply:
                return result
            pending.mkdir(exist_ok=True, mode=0o700)
            if pending.resolve() != pending or pending.stat().st_uid != os.getuid() or pending.stat().st_mode & 0o077:
                raise ValueError('Expected a private quarantine owned by this account')
            for path in candidates:
                target = pending / path.name
                if target.exists() or target.is_symlink():
                    raise ValueError('Pending deletion already exists: ' + target.name)
                path.rename(target)
        # New deployments can proceed as soon as the obsolete directories are detached.
        # Interrupted deletions in the private quarantine finish on the next run.
        obsolete = sorted(pending.iterdir())
        if any(not RELEASE.fullmatch(p.name) or p.is_symlink() or not p.is_dir() for p in obsolete):
            raise ValueError('Unexpected quarantine entry')
        print(f'Purging {len(obsolete)} detached release directories', file=sys.stderr, flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(remove_release, obsolete))
        result['removed'] = [p.name for p in obsolete]
    return result


def remove_release(directory):
    subprocess.run(['/bin/rm', '-rf', str(directory)], check=True)
    if directory.exists():
        raise OSError('Failed to remove ' + str(directory))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.local/state/octospark-compute')
    parser.add_argument('--keep', type=int, default=3)
    parser.add_argument('--min-age-hours', type=float, default=24)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(run(args.state_dir.absolute(), args.apply, args.keep, args.min_age_hours)))
