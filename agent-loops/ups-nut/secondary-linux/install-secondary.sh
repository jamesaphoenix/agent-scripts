#!/usr/bin/env bash
# Installs or refreshes the NUT client on a Linux secondary (the CI box): upsmon watches the
# Eaton through upsd on the hosting box and shuts this box down after two minutes on battery, or
# when the hosting box announces a forced shutdown.
# Idempotent. Run as root from a checkout of agent-scripts on the box:
#   sudo agent-loops/ups-nut/secondary-linux/install-secondary.sh --password-file <file>
#   ... | sudo agent-loops/ups-nut/secondary-linux/install-secondary.sh --password-stdin
# The password is UPSMON_SECONDARY_PASSWORD from /etc/jud/ups-nut.secrets on the hosting box.
# Rerun without a password option to refresh everything else and keep the stored password.
set -euo pipefail
[[ "$(id -u)" == 0 ]] || { echo 'Run as root.' >&2; exit 1; }
case "$(hostname)" in *[Hh]osting*) echo 'refusing: this is the hosting box (the primary)' >&2; exit 1 ;; esac
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
. "$here/settings.env"

password=''
case "${1:-}" in
  --password-file) password="$(head -n 1 "${2:?file}")" ;;
  --password-stdin) IFS= read -r password ;;
  '') password="$(sed -n 's/^MONITOR .* upsmon_secondary \([^ ]*\) secondary$/\1/p' /etc/nut/upsmon.conf 2>/dev/null || true)" ;;
  *) echo "unknown option $1" >&2; exit 1 ;;
esac
[[ "$password" =~ ^[A-Za-z0-9]{16,}$ ]] || { echo 'No valid secondary password given or stored.' >&2; exit 1; }

if ! dpkg -s nut-client >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
  apt-get update -q
  apt-get install -y --no-install-recommends nut-client
fi

install -m 644 "$here/settings.env" /etc/nut/jud-ups.env
rm -f /etc/jud/ups-nut.env /etc/jud/ups-dry-run   # earlier locations
install -m 755 "$here/secondary-linux/jud-ups-shutdown-secondary" /usr/local/sbin/jud-ups-shutdown-secondary
install -m 755 "$here/secondary-linux/jud-ups-event-secondary" /usr/local/sbin/jud-ups-event-secondary
# Removed design: a final-stage wait for the outlet cut (systemd limits that stage to 90 seconds).
rm -f /usr/lib/systemd/system-shutdown/jud-ups-powercycle-wait /etc/tmpfiles.d/jud-ups.conf /etc/jud/ups-powercycle-wait

cd /etc/nut
for f in nut.conf upsmon.conf upssched.conf; do [[ -e "$f.dist-orig" || ! -e "$f" ]] || cp -p "$f" "$f.dist-orig"; done
changed=0
write() {
  local tmp; tmp="$(mktemp "/etc/nut/.$1.XXXXXX")"
  cat > "$tmp"; chown root:nut "$tmp"; chmod 640 "$tmp"
  if cmp -s "$tmp" "/etc/nut/$1"; then rm -f "$tmp"; else mv "$tmp" "/etc/nut/$1"; changed=1; fi
}
write nut.conf <<CONF
# Managed by agent-scripts (agent-loops/ups-nut/secondary-linux/install-secondary.sh).
MODE=netclient
CONF
write upsmon.conf <<CONF
# Managed by agent-scripts (ups-nut). Secondary: fed by the Eaton, told what to do by the
# hosting box. If the UPS was on battery when the hosting box stopped answering, upsmon treats
# it as critical after DEADTIME and shuts down on its own.
RUN_AS_USER nut
MONITOR $UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT 1 upsmon_secondary $password secondary
MINSUPPLIES 1
SHUTDOWNCMD "/usr/local/sbin/jud-ups-shutdown-secondary"
NOTIFYCMD /usr/sbin/upssched
NOTIFYFLAG ONLINE   SYSLOG+EXEC
NOTIFYFLAG ONBATT   SYSLOG+EXEC
NOTIFYFLAG LOWBATT  SYSLOG
NOTIFYFLAG FSD      SYSLOG
NOTIFYFLAG COMMOK   SYSLOG
NOTIFYFLAG COMMBAD  SYSLOG
NOTIFYFLAG SHUTDOWN SYSLOG
NOTIFYFLAG REPLBATT SYSLOG
NOTIFYFLAG NOCOMM   SYSLOG
POLLFREQ 5
POLLFREQALERT 5
DEADTIME 25
POWERDOWNFLAG "/etc/killpower"
OFFDURATION 30
RBWARNTIME 43200
NOCOMMWARNTIME 300
FINALDELAY 5
CONF
write upssched.conf <<CONF
# Managed by agent-scripts (ups-nut). This box shuts down after
# $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS seconds on battery so the battery lasts for the hosting box.
CMDSCRIPT /usr/local/sbin/jud-ups-event-secondary
PIPEFN /run/nut/upssched/upssched.pipe
LOCKFN /run/nut/upssched/upssched.lock
AT ONBATT * START-TIMER onbatt-shutdown $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS
AT ONLINE * CANCEL-TIMER onbatt-shutdown
CONF

# upsmon connects over Tailscale: start after it. It retries by itself if upsd is not up yet.
install -d -m 755 /etc/systemd/system/nut-monitor.service.d
printf '# Managed by agent-scripts (ups-nut).\n[Unit]\nAfter=tailscaled.service\nWants=tailscaled.service\n' \
  > /etc/systemd/system/nut-monitor.service.d/10-jud-after-tailscale.conf
systemctl daemon-reload
systemctl enable nut-monitor.service >/dev/null 2>&1 || true
# The package starts upsmon with its empty sample configuration, which fails until the start limit
# is hit: clear that before the first real start.
systemctl reset-failed nut-monitor.service 2>/dev/null || true
if (( changed )) || ! systemctl is-active --quiet nut-monitor.service; then systemctl restart nut-monitor.service; fi

for attempt in 1 2 3 4 5 6; do upsc "$UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT" ups.status >/dev/null 2>&1 && break; sleep 3; done
echo "UPS status seen from $(hostname): $(upsc "$UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT" ups.status 2>/dev/null || echo 'NOT REACHABLE')"
echo "nut-monitor: $(systemctl is-active nut-monitor.service)"
[[ -e /etc/nut/jud-ups-dry-run ]] && echo 'WARNING: /etc/nut/jud-ups-dry-run exists, a real outage would not shut this box down'
exit 0
