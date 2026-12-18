#!/usr/bin/env bash
# Register a smart-cub-learning repository runner on A Series:
#   provision-burst-runner.sh            a-series-5, label a-series-burst, slot 4
#   provision-burst-runner.sh side       a-series-6, label a-series-side, slot 5
#
# A repository runner, not an organisation one: only smart-cub-learning can
# send it jobs, so octospark (whose runner-slot library admits slots 0 to 3)
# never lands on slot 4. Its label a-series-burst is requested only by the
# smart-cub-learning full tier (lint, then the whiteboard lane), so the four
# pool runners can run all three integration shards beside the unit job.
#
# Run as root. Pass a short-lived REPOSITORY registration token on stdin:
#   gh api -X POST repos/Just-Understanding-Data-Ltd/smart-cub-learning/actions/runners/registration-token --jq .token
# Do not save the token.
set -euo pipefail
case "${1:-burst}" in
  burst) number=5; label=a-series-burst; slot=4 ;;
  side) number=6; label=a-series-side; slot=5 ;;
  *) echo 'Usage: provision-burst-runner.sh [burst|side]' >&2; exit 2 ;;
esac
[[ "$(id -u)" == 0 ]] || { echo 'Run as root on A Series.' >&2; exit 1; }
IFS= read -r token
[[ -n "$token" ]] || { echo 'Registration token is required on stdin.' >&2; exit 1; }
version=2.338.0
sha=af4b794c1bc41d73d40535e3fe092a39f9679cd8d965954c2aca25a05ca41d32
archive="/tmp/actions-runner-linux-x64-${version}.tar.gz"
[[ -f "$archive" ]] || curl -fsSL "https://github.com/actions/runner/releases/download/v${version}/actions-runner-linux-x64-${version}.tar.gz" -o "$archive"
printf '%s  %s\n' "$sha" "$archive" | sha256sum -c -
dir=/home/ci-runner/actions-runner-$number
if [[ ! -f "$dir/.runner" ]]; then
  mkdir -p "$dir"
  tar -xzf "$archive" -C "$dir"
  chown -R ci-runner:ci-runner "$dir"
  ( cd "$dir" && runuser -u ci-runner -- ./config.sh --url https://github.com/Just-Understanding-Data-Ltd/smart-cub-learning \
      --token "$token" --name "a-series-$number" --labels "$label" --work "_work$number" --unattended --replace )
fi
unset token
# Slot 4 or 5: port offset 8000 or 10000 (reviewed in smart-cub-learning scripts/deploy/ci/runner-slot-lib.sh).
printf 'TX_RUNNER_SLOT=%d\n' "$slot" > "$dir/.env"
chown ci-runner:ci-runner "$dir/.env"
chmod 600 "$dir/.env"
cd "$dir"
./svc.sh install ci-runner
./svc.sh start
