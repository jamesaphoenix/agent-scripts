#!/usr/bin/env bash
# Bootstraps or refreshes the A Series hosting box (staging + prod for Octospark and
# Smart Cub). Idempotent. Run as root from a checkout of agent-scripts on the box:
#   sudo agent-loops/a-series-hosting/install-hosting.sh [--retention-apply]
# It installs Docker, the daemon config, memory slices, /srv/jud, the collector network and
# the host jobs, the Docker boot wait for Tailscale and the stack check. It does not create the deploy user, sshd, collector, tunnels or app stacks:
# see README.md for those steps and their order.
set -euo pipefail
[[ "$(id -u)" == 0 ]] || { echo 'Run as root on the hosting box.' >&2; exit 1; }
retention_apply=0; [[ "${1:-}" == --retention-apply ]] && retention_apply=1
source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
here="$source_root/agent-loops/a-series-hosting"
ci="$source_root/agent-loops/a-series-ci"
target=/opt/jud-ci
case "$(hostname)" in *[Hh]osting*) ;; *) echo "refusing: $(hostname) does not look like the hosting box" >&2; exit 1 ;; esac

# 1. Docker Engine from Docker's apt repository (the CI box runs the same major version).
if ! command -v docker >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
  apt-get update -q
  apt-get install -y --no-install-recommends ca-certificates curl git
  install -d -m 755 /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

# 2. Daemon config (shared with the CI box): live-restore, bounded logs, private address pool.
install -d -m 755 /etc/docker
if ! cmp -s "$ci/daemon/daemon.json" /etc/docker/daemon.json; then
  [[ -e /etc/docker/daemon.json ]] && cp -p /etc/docker/daemon.json "/etc/docker/daemon.json.before-$(date +%s)"
  install -m 644 "$ci/daemon/daemon.json" /etc/docker/daemon.json
  if [[ -z "$(docker ps -q)" ]]; then
    systemctl restart docker
  else
    systemctl reload docker
    echo 'daemon.json changed with containers running: reloaded only, restart docker in a window'
  fi
fi
systemctl enable --now docker
[[ "$(docker info --format '{{.CgroupDriver}}')" == systemd ]] || { echo 'Docker is not using the systemd cgroup driver' >&2; exit 1; }

# 3. Memory slices sized for this box.
install -m 644 "$here"/slices/*.slice /etc/systemd/system/
systemctl daemon-reload
systemctl start jud-prod.slice jud-data.slice jud-staging.slice jud-observability.slice

# 4. State directories and the shared telemetry network.
install -d -m 755 /srv/jud /srv/jud/maintenance /srv/jud/tunnels
install -d -m 700 /etc/jud
install -d -m 711 /srv/jud/observability   # jud-deploy reads current.json through it
[ -e /srv/jud/deploy.host.lock ] || : > /srv/jud/deploy.host.lock
chown root:docker /srv/jud/deploy.host.lock; chmod 660 /srv/jud/deploy.host.lock
docker network inspect jud-observability >/dev/null 2>&1 \
  || docker network create --label jud.scope=staging-observability jud-observability >/dev/null

# 5. Tooling under /opt/jud-ci (same root as the CI box, so shared units work unchanged).
install -d -m 755 "$target/agent-loops/a-series-ci/retention" "$target/agent-loops/a-series-hosting"/{cleanup,disk-check,alert,deploy-user,boot,stack-check}
install -m 755 "$ci/retention/jud-image-retention.py" "$ci/retention/collect-snapshot.py" "$target/agent-loops/a-series-ci/retention/"
install -m 644 "$ci/ports.json" "$target/agent-loops/a-series-ci/ports.json"   # port registry read by stack-check
install -m 755 "$here/cleanup/host-cleanup.sh" "$target/agent-loops/a-series-hosting/cleanup/"
install -m 755 "$here/disk-check/disk-check.py" "$target/agent-loops/a-series-hosting/disk-check/"
install -m 755 "$here/alert/host-alert.py" "$target/agent-loops/a-series-hosting/alert/"
install -m 755 "$here"/deploy-user/*.sh "$target/agent-loops/a-series-hosting/deploy-user/"
install -m 755 "$here/boot/wait-for-tailscale.sh" "$target/agent-loops/a-series-hosting/boot/"
install -m 755 "$here/stack-check/stack-check.py" "$target/agent-loops/a-series-hosting/stack-check/"
install -m 644 "$here/stack-check/stack-check.json" "$target/agent-loops/a-series-hosting/stack-check/"
install -m 644 "$here/README.md" "$target/agent-loops/a-series-hosting/README.md"
[[ -e /etc/jud/image-retention.json ]] || install -m 644 "$ci/retention/image-retention.example.json" /etc/jud/image-retention.json

# 6. Host jobs.
install -m 644 "$ci/retention/jud-image-retention.service" "$ci/retention/jud-image-retention.timer" \
  "$here/cleanup/jud-host-cleanup.service" "$here/cleanup/jud-host-cleanup.timer" \
  "$here/disk-check/jud-disk-check.service" "$here/disk-check/jud-disk-check.timer" \
  "$here/stack-check/jud-stack-check.service" "$here/stack-check/jud-stack-check.timer" \
  "$here/alert/jud-host-alert@.service" /etc/systemd/system/
# Docker waits for the Tailscale address at boot. daemon-reload below only re-reads units: Docker is
# NOT restarted (live-restore keeps containers up either way), the drop-in applies from the next boot.
install -d -m 755 /etc/systemd/system/docker.service.d
install -m 644 "$here/boot/10-jud-wait-tailscale.conf" /etc/systemd/system/docker.service.d/10-jud-wait-tailscale.conf
if [[ $retention_apply == 1 ]]; then
  install -d -m 755 /etc/systemd/system/jud-image-retention.service.d
  install -m 644 "$here/retention/10-apply.conf" /etc/systemd/system/jud-image-retention.service.d/10-apply.conf
fi
systemctl daemon-reload
systemctl enable --now jud-image-retention.timer jud-host-cleanup.timer jud-disk-check.timer jud-stack-check.timer
echo 'boot: docker.service now waits for the Tailscale address (takes effect at the next boot; Docker was not restarted)'

docker --version; docker compose version
systemctl list-timers 'jud-*' --no-pager
if [[ -e /etc/systemd/system/jud-image-retention.service.d/10-apply.conf ]]; then
  echo 'retention: APPLY mode'
else
  echo 'retention: dry run (rerun with --retention-apply after reviewing the journal)'
fi
[[ -e /etc/jud/staging-backups-service.env && -e /etc/jud/host-alert.env ]] \
  || echo 'note: email alerts are inactive until /etc/jud/staging-backups-service.env (op token) and /etc/jud/host-alert.env (JUD_ALERT_RECIPIENT=...) exist and op is installed'
