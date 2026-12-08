#!/usr/bin/env bash
# Installs or refreshes NUT on the hosting box, the primary: it owns the Eaton's USB cable, runs
# the driver and upsd, decides when to shut down and tells the UPS to cut the outlets at the end.
# Idempotent. Run as root from a checkout of agent-scripts on the box:
#   sudo agent-loops/ups-nut/primary/install-primary.sh
# It generates the two upsd passwords once into /etc/jud/ups-nut.secrets (root only) and never
# prints them. The secondaries' installers take the secondary password from a file or stdin.
# Plans in /etc/jud/ups-shutdown.d other than host.json come from the application repositories.
set -euo pipefail
[[ "$(id -u)" == 0 ]] || { echo 'Run as root on the hosting box.' >&2; exit 1; }
case "$(hostname)" in *[Hh]osting*) ;; *) echo "refusing: $(hostname) does not look like the hosting box" >&2; exit 1 ;; esac
source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
here="$source_root/agent-loops/ups-nut"
target=/opt/jud-ci/agent-loops/ups-nut
# shellcheck disable=SC1091
. "$here/settings.env"
(( UPS_ON_DELAY_SECONDS > UPS_OFF_DELAY_SECONDS )) || { echo 'UPS_ON_DELAY_SECONDS must exceed UPS_OFF_DELAY_SECONDS' >&2; exit 1; }
(( PRIMARY_POWERCYCLE_WAIT > UPS_OFF_DELAY_SECONDS + 15 && PRIMARY_POWERCYCLE_WAIT < 75 )) || { echo 'PRIMARY_POWERCYCLE_WAIT must be above UPS_OFF_DELAY_SECONDS + 15 and below 75' >&2; exit 1; }

# 1. Packages.
if ! dpkg -s nut-server nut-client >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
  apt-get update -q
  apt-get install -y --no-install-recommends nut-server nut-client
fi

# 2. Tooling, settings, state.
install -d -m 755 "$target/primary" /etc/jud/ups-shutdown.d
install -d -m 700 /var/lib/jud-ups
chmod 711 /var/lib/jud-ups   # nut traverses it to reach events/
install -d -m 750 -o nut -g nut /var/lib/jud-ups/events
install -m 644 "$here/settings.env" /etc/nut/jud-ups.env
rm -f /etc/jud/ups-nut.env /etc/jud/ups-dry-run /var/lib/jud-ups/events/secondaries-shutdown   # earlier locations
install -m 644 "$here/settings.env" "$here/README.md" "$target/"
install -m 755 "$here/primary/stacks.py" "$here/primary/ups-check.py" "$here/primary/ups-notify.py" "$target/primary/"
install -m 755 "$here/primary/jud-ups-shutdown" "$here/primary/jud-ups-event" /usr/local/sbin/
install -m 644 "$here/primary/host.json" /etc/jud/ups-shutdown.d/host.json
# The alert script carries the hints for the two UPS units; refresh it if the hosting tooling is installed.
alert="$source_root/agent-loops/a-series-hosting/alert/host-alert.py"
[[ -d /opt/jud-ci/agent-loops/a-series-hosting/alert && -f "$alert" ]] && install -m 755 "$alert" /opt/jud-ci/agent-loops/a-series-hosting/alert/host-alert.py

# 3. Passwords for the two upsd users, generated once.
secrets=/etc/jud/ups-nut.secrets
if [[ ! -s "$secrets" ]]; then
  ( umask 077
    printf 'UPSMON_PRIMARY_PASSWORD=%s\nUPSMON_SECONDARY_PASSWORD=%s\n' \
      "$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28)" \
      "$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28)" > "$secrets" )
fi
chmod 600 "$secrets"
# shellcheck disable=SC1090
. "$secrets"

# 4. NUT configuration. The packaged files are kept once as *.dist-orig.
cd /etc/nut
for f in nut.conf ups.conf upsd.conf upsd.users upsmon.conf upssched.conf; do
  [[ -e "$f.dist-orig" || ! -e "$f" ]] || cp -p "$f" "$f.dist-orig"
done
write() {  # write <file>: stdin to /etc/nut/<file>, root:nut 640; sets changed=1 if it differs
  local tmp; tmp="$(mktemp "/etc/nut/.$1.XXXXXX")"
  cat > "$tmp"; chown root:nut "$tmp"; chmod 640 "$tmp"
  if cmp -s "$tmp" "/etc/nut/$1"; then rm -f "$tmp"; else mv "$tmp" "/etc/nut/$1"; changed=1; fi
}
changed=0
write nut.conf <<CONF
# Managed by agent-scripts (agent-loops/ups-nut/primary/install-primary.sh).
MODE=netserver
# If this box is still powered this many seconds after telling the UPS to cut the outlets, the cut
# never came (failed command): reboot rather than sit powered off for ever. systemd kills the
# final shutdown stage after 90 seconds, so this must stay below that.
POWEROFF_WAIT=$PRIMARY_POWERCYCLE_WAIT
CONF
write ups.conf <<CONF
# Managed by agent-scripts (ups-nut). Eaton 3P Ellipse 1300 on USB.
maxretry = 3

[$UPS_NAME]
    driver = usbhid-ups
    port = auto
    vendorid = 0463
    productid = FFFF
    desc = "Eaton 3P 1300: hosting box, CI box, Mac Studio"
    offdelay = $UPS_OFF_DELAY_SECONDS
    ondelay = $UPS_ON_DELAY_SECONDS
    lowbatt = $UPS_LOW_BATTERY_PERCENT
CONF
write upsd.conf <<CONF
# Managed by agent-scripts (ups-nut). Loopback for the local upsmon, Tailscale for the secondaries.
LISTEN 127.0.0.1 $PRIMARY_PORT
LISTEN $PRIMARY_ADDRESS $PRIMARY_PORT
# Keep serving the local upsmon if the Tailscale address is missing at start; jud-ups-check
# restarts upsd once it appears.
ALLOW_NOT_ALL_LISTENERS true
CONF
write upsd.users <<CONF
# Managed by agent-scripts (ups-nut). Passwords come from /etc/jud/ups-nut.secrets.
[upsmon_primary]
    password = $UPSMON_PRIMARY_PASSWORD
    upsmon primary

[upsmon_secondary]
    password = $UPSMON_SECONDARY_PASSWORD
    upsmon secondary
CONF
write upsmon.conf <<CONF
# Managed by agent-scripts (ups-nut). Primary: this box feeds from the UPS and controls it.
RUN_AS_USER nut
MONITOR $UPS_NAME@localhost 1 upsmon_primary $UPSMON_PRIMARY_PASSWORD primary
MINSUPPLIES 1
SHUTDOWNCMD "/usr/local/sbin/jud-ups-shutdown"
NOTIFYCMD /usr/sbin/upssched
POLLFREQ 5
POLLFREQALERT 5
# Seconds the primary waits for the secondaries to log out after it sets the forced shutdown.
HOSTSYNC 30
DEADTIME 25
POWERDOWNFLAG "/etc/killpower"
OFFDURATION 30
RBWARNTIME 43200
NOCOMMWARNTIME 300
FINALDELAY 5
NOTIFYFLAG ONLINE   SYSLOG+EXEC
NOTIFYFLAG ONBATT   SYSLOG+EXEC
NOTIFYFLAG LOWBATT  SYSLOG+EXEC
NOTIFYFLAG FSD      SYSLOG+EXEC
NOTIFYFLAG COMMOK   SYSLOG+EXEC
NOTIFYFLAG COMMBAD  SYSLOG+EXEC
NOTIFYFLAG SHUTDOWN SYSLOG+EXEC
NOTIFYFLAG REPLBATT SYSLOG+EXEC
NOTIFYFLAG NOCOMM   SYSLOG+EXEC
CONF
write upssched.conf <<CONF
# Managed by agent-scripts (ups-nut). The hosting box itself shuts down only at low battery
# (upsmon does that natively). These timers cover the secondaries, which shut themselves down
# after $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS seconds on battery: once mains has been back for
# $MAINS_STABLE_RESTART_SECONDS seconds, jud-ups-event restarts this box through the UPS outlet
# cycle if a secondary is still off, because only the outlet cycle switches them on again.
CMDSCRIPT /usr/local/sbin/jud-ups-event
PIPEFN /run/nut/upssched/upssched.pipe
LOCKFN /run/nut/upssched/upssched.lock
AT ONBATT   * CANCEL-TIMER mains-restart
AT ONBATT   * START-TIMER secondaries-down $((SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS + 20))
AT ONBATT   * EXECUTE onbatt
AT ONLINE   * CANCEL-TIMER secondaries-down
AT ONLINE   * START-TIMER mains-restart $MAINS_STABLE_RESTART_SECONDS
AT ONLINE   * EXECUTE online
AT LOWBATT  * EXECUTE lowbatt
AT FSD      * EXECUTE fsd
AT SHUTDOWN * EXECUTE shutdown
AT COMMBAD  * START-TIMER commbad 120
AT COMMOK   * CANCEL-TIMER commbad commok
AT NOCOMM   * EXECUTE nocomm
AT REPLBATT * EXECUTE replbatt
CONF

# 5. Units: upsd waits for Tailscale, resume after Docker, the check timer and the event mailer.
install -d -m 755 /etc/systemd/system/nut-server.service.d
install -m 644 "$here/primary/10-jud-wait-tailscale.conf" /etc/systemd/system/nut-server.service.d/10-jud-wait-tailscale.conf
install -m 644 "$here/primary/jud-ups-resume.service" "$here/primary/jud-ups-check.service" "$here/primary/jud-ups-check.timer" \
  "$here/primary/jud-ups-notify.path" "$here/primary/jud-ups-notify.service" /etc/systemd/system/
systemctl daemon-reload
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --action=change || true

# 6. Start or refresh. Restarting NUT never touches the load: the UPS keeps its outlets on.
systemctl enable nut-driver-enumerator.service nut-server.service nut-monitor.service nut.target >/dev/null 2>&1 || true
systemctl enable jud-ups-resume.service >/dev/null
all_active=1
for unit in "nut-driver@$UPS_NAME.service" nut-server.service nut-monitor.service; do
  systemctl is-active --quiet "$unit" || all_active=0
done
if (( changed )) || (( ! all_active )); then
  rm -f /etc/killpower
  systemctl reset-failed nut-server.service nut-monitor.service 2>/dev/null || true
  systemctl restart nut-driver-enumerator.service
  sleep 2
  systemctl restart "nut-driver@$UPS_NAME.service" || true
  systemctl restart nut-server.service
  systemctl restart nut-monitor.service
fi
systemctl enable --now jud-ups-check.timer jud-ups-notify.path >/dev/null

# 7. Report.
for attempt in 1 2 3 4 5 6 7 8 9 10; do upsc "$UPS_NAME@localhost" ups.status 2>/dev/null | grep -Eq '\b(OL|OB)\b' && break; sleep 3; done
echo "UPS status: $(upsc "$UPS_NAME@localhost" ups.status 2>/dev/null || echo 'NOT ANSWERING')"
echo "charge $(upsc "$UPS_NAME@localhost" battery.charge 2>/dev/null)%, runtime $(upsc "$UPS_NAME@localhost" battery.runtime 2>/dev/null)s, off/on delay $(upsc "$UPS_NAME@localhost" ups.delay.shutdown 2>/dev/null)/$(upsc "$UPS_NAME@localhost" ups.delay.start 2>/dev/null)s"
systemctl is-active "nut-driver@$UPS_NAME.service" nut-server.service nut-monitor.service | paste -sd' ' -
python3 "$target/primary/stacks.py" plan || true
[[ -e /etc/nut/jud-ups-dry-run ]] && echo 'WARNING: /etc/nut/jud-ups-dry-run exists, a real outage would not shut anything down'
echo "secondary password: sudo grep UPSMON_SECONDARY_PASSWORD $secrets"
