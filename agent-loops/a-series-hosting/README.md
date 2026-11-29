# A Series hosting box

`jamesaphoenix-ai-series-hosting` (Tailscale `100.89.165.104`, Ubuntu 26.04, 24 cores, 28 GiB
RAM, 915 GB NVMe) hosts staging and production for Octospark and Smart Cub (compose projects
`octospark-{staging,prod}` and `trace-learn-{staging,prod}`), the two staging Postgres
containers, four Cloudflare tunnel connectors and one shared OpenTelemetry collector.

The CI box (`jamesaphoenix-ai-series-ci-server`, `100.124.34.45`, see `../a-series-ci/`) only
builds and deploys. Hetzner stays the second load-balancer origin for both productions.

## What runs here

| Unit | Schedule | What it does |
|---|---|---|
| `jud-image-retention.timer` | hourly | Release and image retention (`../a-series-ci/retention/`, shared code). Keeps the current release, two healthy ones, anything under 48 hours and every image a container references. Dry run until installed with `--retention-apply` |
| `jud-host-cleanup.timer` | daily 04:10 | `cleanup/host-cleanup.sh`: dangling image layers, build cache over 7 days, journal over 1 GiB. Never containers, volumes or tagged images. Skips while a deploy holds `/srv/jud/deploy.host.lock` |
| `jud-disk-check.timer` | every 15 min | `disk-check/disk-check.py`: warning at 75% used, critical at 85% used, 85% inodes or under 50 GiB free. Critical exits 1 once (then daily), which triggers the alert |
| `jud-host-alert@.service` | on failure | `alert/host-alert.py`: one email per unit per day through Resend |
| `jud-{prod,staging,data,observability}.slice` | always | Memory ceilings, below |

The staging backup timer and the staging database and OTLP firewall units are installed by the
Octospark repo (`scripts/ops/staging-backups/install.sh`, `deploy/minisforum/prepare_host.py`).

Pause switches: `touch /srv/jud/maintenance/retention-disabled` or
`/srv/jud/maintenance/cleanup-disabled`.

## Memory budget (28 GiB)

| Slice | MemoryHigh | MemoryMax | Holds (sum of container limits) |
|---|---|---|---|
| `jud-prod.slice` | 10 GiB | 11 GiB | `octospark-prod` 5.9, `trace-learn-prod` 2.7, two prod tunnels 0.5. No swap |
| `jud-staging.slice` | 9 GiB | 10 GiB | `octospark-staging` 5.8, `trace-learn-staging` 2.5, two staging tunnels 0.5 |
| `jud-data.slice` | 3.5 GiB | 4 GiB | two staging Postgres at 2 GiB each. No swap |
| `jud-observability.slice` | 896 MiB | 1 GiB | collector (768m) |
| **Allocated** | | **26 GiB** | 2 GiB left for the kernel, Docker, Tailscale and page cache |

These are ceilings, not usage: the same stacks used well under half their limits on the shared
box. If the box swaps, lower staging first (`systemctl set-property jud-staging.slice MemoryMax=8G`).
`tests/test_a_series_hosting.py` fails if a slice cannot hold its workloads or the total
exceeds the box.

## Install order

All root steps run on the box. The sudo credential is `op://api-keys/A Series Hosting sudo/password`.

1. **Host**: clone agent-scripts, then `sudo agent-loops/a-series-hosting/install-hosting.sh`.
   Installs Docker, `daemon.json`, slices, `/srv/jud`, the `jud-observability` network and the
   timers. Safe to rerun.
2. **Deploy user**: `sudo deploy-user/setup-jud-deploy.sh <public-key-file>` with the public
   half of `op://api-keys/A Series CI deploy SSH`.
3. **Deploy sshd**: `sudo deploy-user/setup-deploy-sshd.sh --dry-run`, then `--apply`. Tailscale
   SSH owns port 22 on the tailnet address, so sshd listens on `100.89.165.104:2222`, key only,
   `jud-deploy` only, from the CI box only. It prints the two `known_hosts` lines to add to
   `runner-hooks/a-series-deploy-known-hosts`; rerun `../a-series-ci/install-runtime.sh` on the
   CI box afterwards so runners pick them up. `runner-hooks/setup-deploy-ssh.sh` sends port
   2222 for this host.
4. **Collector**: render and apply from `host-observability/`:
   ```sh
   python3 build.py --profile hosting > config.json
   python3 build.py --profile hosting --compose --docker-gid "$(getent group docker | cut -d: -f3)" > compose.json
   sudo ./apply-hosting.sh --dry-run credentials.json && sudo ./apply-hosting.sh --apply credentials.json
   curl -fsS http://127.0.0.1:32133/health/status
   ```
   `credentials.json` is the collector's Google credential, copied from the CI box's
   `/srv/jud/observability/credentials/` (first install only).
5. **Alerts**: install `op`, then the Octospark staging backup tooling (it writes
   `/etc/jud/staging-backups-service.env`). Create `/etc/jud/host-alert.env` (mode 600) with
   `JUD_ALERT_RECIPIENT=<address>`. Test: `sudo systemctl start jud-host-alert@test.service`.
6. **Staging data, stacks and tunnels**: from the app repos (`prepare_host.py`, release
   workflows) and `../a-series-ci/tunnels/install-tunnel.sh`.
7. **Retention in apply mode**: after a day of dry-run output looks right
   (`journalctl -u jud-image-retention.service -n 80`), rerun the installer with
   `--retention-apply`.

## Ports

Same registry as `../a-series-ci/ports.json`: APIs on loopback (32080, 32090, 32180 staging;
32081, 32091, 32181 prod), collector ingress on the Tailscale address (32018, 32019, 32118,
32119) with health on `127.0.0.1:32133`, staging Postgres on the Tailscale address (32432,
32433), deploy sshd on the Tailscale address (2222).

## Disk full

1. `df -h /` and `docker system df`.
2. `sudo /opt/jud-ci/agent-loops/a-series-hosting/cleanup/host-cleanup.sh --apply`.
3. `sudo python3 /opt/jud-ci/agent-loops/a-series-ci/retention/jud-image-retention.py --report --top 40`
   shows the largest unreferenced images; `--apply --max-images 0` is a deliberate full reclaim.
4. Never `docker system prune`, `docker volume prune` or `docker container prune` here: stopped
   stacks are rollback targets and the staging databases live in volumes.

## Rollback

`sudo systemctl disable --now jud-image-retention.timer jud-host-cleanup.timer jud-disk-check.timer`
stops every job. Removing `/etc/systemd/system/jud-*.slice` and recreating containers returns
them to `system.slice`. Removing `/etc/ssh/sshd_config.d/10-jud-deploy.conf` and stopping
`ssh.socket` closes the deploy path.

Tests: `python3 -m unittest tests.test_a_series_hosting` and
`cd host-observability && python3 -m unittest test_build`.
