#!/usr/bin/env bash
# Daily disk hygiene for the hosting box. Deliberately conservative: this daemon runs
# production. It removes only dangling image layers, build cache older than a week and old
# journal entries. It never prunes containers (stopped stacks are rollback targets), never
# prunes volumes (staging databases and Redis live in them) and never touches tagged images
# (jud-image-retention owns release images). Skips while a deploy holds the host lock.
#   host-cleanup.sh [--apply]      default is a dry run
set -euo pipefail
LOCK=/srv/jud/deploy.host.lock
DISABLED=/srv/jud/maintenance/cleanup-disabled
JOURNAL_MAX="${JUD_JOURNAL_MAX:-1G}"
mode="${1:---dry-run}"
[[ -e "$DISABLED" ]] && { echo "disabled by $DISABLED"; exit 0; }
before="$(df --output=avail -BG / | tail -1 | tr -dc 0-9)"
if [[ "$mode" != --apply ]]; then
  echo "dry run. dangling images: $(docker image ls -q --filter dangling=true | wc -l)"
  docker system df
  echo "would: docker image prune -f; docker builder prune -f --filter until=168h; journalctl --vacuum-size=$JOURNAL_MAX"
  exit 0
fi
exec 9<>"$LOCK"
flock -n 9 || { echo "deploy in progress (host lock busy): skipping"; exit 0; }
docker image prune -f | tail -1
docker builder prune -f --filter until=168h | tail -1
journalctl --vacuum-size="$JOURNAL_MAX" 2>&1 | tail -1
after="$(df --output=avail -BG / | tail -1 | tr -dc 0-9)"
echo "SUMMARY free_before_gib=$before free_after_gib=$after reclaimed_gib=$((after-before))"
