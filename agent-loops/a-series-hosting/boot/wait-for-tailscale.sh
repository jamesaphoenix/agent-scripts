#!/usr/bin/env bash
# Runs as ExecStartPre of docker.service (see 10-jud-wait-tailscale.conf). Waits, for a bounded
# time, until the hosting box's Tailscale address is assigned to an interface, so containers that
# publish on it (staging Postgres, the collector) can bind when Docker starts them at boot.
# It ALWAYS exits 0: if the address never appears it logs a warning and lets Docker start, so the
# loopback-bound production stacks never depend on Tailscale.
# The address is the single constant below; override with JUD_TAILSCALE_ADDRESS in /etc/jud/boot.env.
# Test hooks: JUD_WAIT_TIMEOUT, JUD_WAIT_INTERVAL (seconds), JUD_WAIT_ADDR_CMD (prints addresses).
set -u
ADDRESS="${JUD_TAILSCALE_ADDRESS:-100.89.165.104}"
TIMEOUT="${JUD_WAIT_TIMEOUT:-120}"
INTERVAL="${JUD_WAIT_INTERVAL:-2}"
ADDR_CMD="${JUD_WAIT_ADDR_CMD:-ip -4 -o addr show}"

present() {
  # Whole-address match: the address followed by / or whitespace or end, not a prefix of another.
  $ADDR_CMD 2>/dev/null | grep -Eq "(^|[[:space:]])${ADDRESS//./\\.}(/|[[:space:]]|$)"
}

waited=0
while ! present; do
  if (( waited >= TIMEOUT )); then
    echo "jud-wait-tailscale: WARNING $ADDRESS not assigned after ${TIMEOUT}s; starting Docker anyway (containers published on it may fail to start until the stack check heals them)"
    exit 0
  fi
  sleep "$INTERVAL"
  waited=$((waited + INTERVAL))
done
echo "jud-wait-tailscale: $ADDRESS is assigned (waited ${waited}s)"
exit 0
