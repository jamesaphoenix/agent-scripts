# A Series GitHub Actions host

Four organisation runners, `a-series-runner-1` through `-4`, run as the
dedicated `ci-runner` account. The account has standard Docker group access,
which grants effective host-root access; it must never receive James's dotfiles,
home directory, SSH agent, or a persistent 1Password service token.

The runner service `.env` files set `TX_RUNNER_SLOT=0..3` and point to the
started/completed hooks in `/opt/jud-ci/runner-hooks/`. The started hook checks
disk and admits at most two heavy jobs. Linux uses `/` for the disk check;
the floor is 100 GiB plus 20 GiB for each active worker. Control jobs retain
their exact allowlist in `lib/ci-admission.py`.

`jud-ci-cleanup.timer` runs daily at 04:10 host time. It removes only detached
CI containers labelled with a dead creator PID and age at least three hours,
anonymous unattached volumes, dangling images, build cache older than seven
days, tagged images that no container uses and that are older than three days
(keeping the newest two of each repository, so CI builds keep a warm `--cache-from`;
added 18 Dec 2026 when about 1,000 build tags held 540 GB and `/` was 91% full), and
runner checkouts idle for seven days. While a job is active it waits up to 30 minutes for the host to go idle, then skips
image, cache and checkout pruning. `/tmp` is a 30 GB tmpfs, so every run (even
with jobs active) also removes Vitest compile-cache files unused for a day and
the runner user's `/tmp/<nanoid>` Vitest folders untouched for six hours. It never prunes named volumes or tagged images.
Run `python3 /opt/jud-ci/agent-loops/a-series-ci/cleanup.py` for a dry run.

`jud-ci-cache-cleanup.timer` runs weekly (Sunday 03:30 host time). It is the only
place the persistent CI caches under `/home/ci-runner/.cache/octospark-ci` and
`/home/ci-runner/.cache/trace-learn-ci` (pnpm store, Turbo, local BuildKit
caches) are removed: jobs never prune them. `cache-cleanup.sh` runs each
repository's own `scripts/deploy/ci/host-cache-cleanup.sh` from the newest
runner workspace checkout (entries unused for 14 days, `pnpm store prune`) and
then prunes the `octospark-cache-builder` and `trace-learn-cache-builder`
BuildKit containers through `buildctl` (14 days, 40 GB kept). Run
`sudo -u ci-runner /opt/jud-ci/agent-loops/a-series-ci/cache-cleanup.sh --dry-run`
to see what it would remove.
Pause with `/home/ci-runner/.local/state/a-series-ci/disabled`.

After updating this source on the MacBook, copy only the maintained `lib/`,
`runner-hooks/`, and `agent-loops/a-series-ci/` paths to `/opt/jud-ci/` on A
Series, set ownership to root and modes to 755, then restart the runners.

## Burst runner (smart-cub-learning only)

`a-series-5` is a repository runner of `smart-cub-learning` (label `a-series-burst`, `TX_RUNNER_SLOT=4`, port offset
8000, work folder `_work5`, service `actions.runner.Just-Understanding-Data-Ltd-smart-cub-learning.a-series-5`). Only
that repository's full tier requests it, for lint and then the whiteboard lane, so the four pool runners can run all three
integration shards beside the unit job (releases about 24 minutes before it, about 17 projected after). Octospark never
receives a job on it: its slot library admits slots 0 to 3. Added 18 Dec 2026 with one runner rather than two because `/`
was 91% full (85 GB free, mostly octospark's tagged images) and each smart-cub-learning checkout takes 13 to 22 GB.

`a-series-6` (label `a-series-side`, slot 5, offset 10000, `_work6`) is the second repository runner. It takes the
push-triggered side workflows (web, Code SDK Docs, studio and whiteboard deploys, the GCP monitoring sync and the mobile
fixture gate), which otherwise took pool runners from the full tier the same push starts. Fallback variable:
`CI_SIDE_RUNNER_LABEL=a-series`. Added the same night, after the daily image purge took `/` from 91% to 49%.

Register them with `sudo agent-loops/a-series-ci/provision-burst-runner.sh [burst|side]`, passing a repository registration token on
stdin (the script shows how to mint one). If it is down, set the `smart-cub-learning` repository variable
`CI_FULL_TIER_BURST_LABEL=a-series` so those jobs return to the pool, then remove the variable once it is back.

## Rebuild

On a fresh Ubuntu 26.04 A Series host, install Docker Engine, Buildx,
Compose, `qemu-user-binfmt`, `ffmpeg`, Go, the 1Password CLI and Google Cloud CLI.
Install the official Node 22 build with `sudo agent-loops/a-series-ci/install-node22.sh`.
Ubuntu's Node 22 package on this host lacks TypeScript type stripping, which
the auth worker tests need. The installer verifies Node's published SHA-256
checksum and links Node/Corepack under `/usr/local/bin`. Install the CLIs
from their signed vendor APT repositories. Confirm `qemu-aarch64` is
registered in `/proc/sys/fs/binfmt_misc/`, and confirm the Docker socket is
`/var/run/docker.sock`.

From a checked-out Octospark workspace with dependencies installed, run
`sudo env PATH=/usr/local/bin:/usr/bin:/bin pnpm --filter @tx-agent-kit/web exec playwright install-deps chromium`
once to install Chromium's Linux system libraries and fonts. Browser jobs then
run `playwright install chromium` as `ci-runner` without sudo.

Create the GitHub organisation runner group `a-series-ci` with access only to
`octospark` and `smart-cub-learning`, and disable public repositories. From
this checkout on A Series, run `sudo agent-loops/a-series-ci/install-runtime.sh`.
Pass a short-lived organisation runner registration token on stdin to
`sudo agent-loops/a-series-ci/provision-runners.sh`. That script verifies the
pinned GitHub runner archive, registers four runner services and sets their
slot and hook environments. Do not save the registration token. If the runner
group or repository access changes, verify them through the GitHub API.

Release jobs read `op://api-keys/A Series CI deploy SSH/private_key` once per
job and write it only inside `RUNNER_TEMP`. The matching public key is
authorised for `mydocker@100.123.72.113`, `root@100.81.18.118`, and
`jamesphoenix@jamess-mac-studio`. Host keys in
`runner-hooks/a-series-deploy-known-hosts` were checked against the MacBook's
existing known hosts during migration. Keep this file pinned when rebuilding.
GitHub injects the 1Password service token and Google service-account JSON
into the relevant jobs; neither belongs in the runner home.

Run `sudo agent-loops/a-series-ci/install-runtime.sh` after pulling changes
on A Series, then restart each idle `jud-actions-runner-N.service`. Check
`systemctl status jud-ci-cleanup.timer` and the GitHub runner group before
using the host for releases.
