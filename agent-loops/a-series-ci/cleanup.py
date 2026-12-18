#!/usr/bin/env python3
"""Conservative daily cleanup for the dedicated A Series CI Docker daemon."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

# /tmp on the A Series CI host is a 30 GB tmpfs (memory). Vitest's Node compile
# cache never evicts, and web unit runs leave /tmp/<nanoid>/client folders; on
# 18 Dec 2026 they filled it and a full tier failed with ENOSPC.
COMPILE_CACHE = 'tx-agent-kit-vitest-compile-cache'
COMPILE_CACHE_MAX_AGE = 86400
VITEST_TEMP = re.compile(r'^[A-Za-z0-9_-]{21}$')
VITEST_TEMP_MAX_AGE = 6 * 3600

# Tagged images. Every CI build tags its images (octospark-renderer:ci-<sha> and
# the like) and `docker image prune` only removes dangling ones, so on 18 Dec 2026
# about 1,000 tagged images held 540 GB and / was 91% full. An image is purged
# when no container (running or stopped) uses it and it is older than three days;
# the newest two of each repository stay as warm --cache-from sources. A purged
# image is pulled or rebuilt again when a job needs it.
IMAGE_MAX_AGE = 72 * 3600
IMAGE_KEEP_PER_REPOSITORY = 2
IDLE_WAIT_SECONDS = 30 * 60


def run(*args, apply=False):
    print(('run' if apply else 'dry-run') + ': ' + ' '.join(args), flush=True)
    if apply:
        subprocess.run(args, check=True, timeout=900)


def active_workers():
    result = subprocess.run(['pgrep', '-f', 'Runner.Worker'], capture_output=True, text=True)
    return [int(pid) for pid in result.stdout.split() if pid.isdecimal()]


def orphaned_containers():
    result = subprocess.run(['docker', 'ps', '-aq', '--filter', 'label=com.jud.ephemeral'], check=True, capture_output=True, text=True)
    for container_id in result.stdout.split():
        inspect = subprocess.run(['docker', 'inspect', container_id], check=True, capture_output=True, text=True)
        item = json.loads(inspect.stdout)[0]
        labels = item['Config'].get('Labels') or {}
        if labels.get('com.jud.creator-host') != subprocess.check_output(['hostname', '-s'], text=True).strip():
            continue
        pid = labels.get('com.jud.creator-pid', '')
        if not pid.isdecimal():
            continue
        created = datetime.fromisoformat(item['Created'].replace('Z', '+00:00'))
        if (datetime.now(timezone.utc) - created).total_seconds() < 3 * 3600:
            continue
        if Path('/proc', pid).exists():
            continue
        yield container_id


def image_created(text):
    """Docker's CreatedAt, for example '2026-12-11 18:40:32 +0000 GMT', as epoch seconds."""
    stamp = ' '.join(text.split()[:3])
    return datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S %z').timestamp()


def stale_images(images, in_use, now, max_age=IMAGE_MAX_AGE, keep=IMAGE_KEEP_PER_REPOSITORY):
    """References (repository:tag) to remove: tagged images no container uses,
    older than max_age, beyond the newest `keep` of their repository. Dangling
    images (<none>) are left to `docker image prune`."""
    by_repository = {}
    for image in images:
        if image['Repository'] == '<none>' or image['Tag'] == '<none>':
            continue
        by_repository.setdefault(image['Repository'], []).append(image)
    stale = []
    for repository, items in sorted(by_repository.items()):
        items.sort(key=lambda item: (image_created(item['CreatedAt']), item['Tag']), reverse=True)
        for item in items[keep:]:
            if item['ID'] in in_use or str(item.get('Containers', '0')) not in ('0', 'N/A'):
                continue
            if now - image_created(item['CreatedAt']) <= max_age:
                continue
            stale.append(f"{repository}:{item['Tag']}")
    return stale


def purge_images(apply=False, now=None):
    now = time.time() if now is None else now
    listing = subprocess.run(['docker', 'image', 'ls', '--format', 'json'], check=True, capture_output=True, text=True)
    images = [json.loads(line) for line in listing.stdout.splitlines() if line.strip()]
    used = subprocess.run(['docker', 'ps', '-aq', '--no-trunc'], check=True, capture_output=True, text=True).stdout.split()
    in_use = set()
    if used:
        inspect = subprocess.run(['docker', 'inspect', '--format', '{{.Image}}', *used], check=True, capture_output=True, text=True)
        for image_id in inspect.stdout.split():
            in_use.add(image_id.removeprefix('sha256:')[:12])
    stale = stale_images(images, in_use, now)
    print(('purging' if apply else 'would purge') + f' {len(stale)} of {len(images)} images', flush=True)
    for start in range(0, len(stale), 50):
        batch = stale[start:start + 50]
        print(('run' if apply else 'dry-run') + f': docker image rm ({len(batch)} references)', flush=True)
        if apply:
            # Without --force: an image a container started using since the listing stays.
            subprocess.run(['docker', 'image', 'rm', *batch], check=False, timeout=900)
    return stale


def wait_for_idle(seconds=IDLE_WAIT_SECONDS, poll=60):
    """Wait up to `seconds` for running jobs to finish, so a nightly tier that
    overlaps the timer delays the cleanup instead of skipping it."""
    deadline = time.monotonic() + seconds
    while active_workers():
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)
    return True


def prune_tmp(tmp, apply=False, now=None):
    """Remove compile-cache files unused for a day and the current user's vitest
    temp folders untouched for six hours. Both are safe while jobs run: Node
    rebuilds a missing cache entry, and no job lives six hours."""
    now = time.time() if now is None else now
    removed = []
    cache = tmp / COMPILE_CACHE
    if cache.is_dir() and not cache.is_symlink():
        for path in cache.rglob('*'):
            if path.is_file() and not path.is_symlink() and now - path.stat().st_mtime > COMPILE_CACHE_MAX_AGE:
                removed.append(path)
                if apply:
                    path.unlink(missing_ok=True)
    for path in tmp.iterdir() if tmp.is_dir() else []:
        if (VITEST_TEMP.match(path.name) and path.is_dir() and not path.is_symlink()
                and path.stat().st_uid == os.getuid() and now - path.stat().st_mtime > VITEST_TEMP_MAX_AGE):
            removed.append(path)
            if apply:
                shutil.rmtree(path, ignore_errors=True)
    print(('removed' if apply else 'would remove') + f' {len(removed)} stale /tmp entries', flush=True)
    return removed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    state = Path('/home/ci-runner/.local/state/a-series-ci')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (state / 'disabled').exists():
        print('A Series CI cleanup disabled')
        return
    with (state / 'cleanup.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another cleanup is running')
            return
        prune_tmp(Path('/tmp'), apply=args.apply)
        for container_id in orphaned_containers():
            run('docker', 'rm', '-f', container_id, apply=args.apply)
        if not (wait_for_idle() if args.apply else not active_workers()):
            print('Active runner jobs: skip image, cache and workspace pruning')
            return
        run('docker', 'volume', 'prune', '-f', apply=args.apply)
        run('docker', 'image', 'prune', '-f', apply=args.apply)
        purge_images(apply=args.apply)
        run('docker', 'builder', 'prune', '-f', '--filter', 'until=168h', apply=args.apply)
        for runner in sorted(Path('/home/ci-runner').glob('actions-runner-[1-4]')):
            work = runner / '_work'
            if not work.is_dir():
                continue
            for directory in work.iterdir():
                if directory.name.startswith('_') or not directory.is_dir() or directory.is_symlink():
                    continue
                age = datetime.now(timezone.utc).timestamp() - directory.stat().st_mtime
                if age > 7 * 86400:
                    run('rm', '-rf', '--', str(directory), apply=args.apply)


if __name__ == '__main__':
    main()
