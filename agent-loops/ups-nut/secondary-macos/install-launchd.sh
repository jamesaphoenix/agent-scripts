#!/usr/bin/env bash
# Installs or refreshes the NUT client on the Mac Studio as the launchd agent com.jud.ups-nut:
# upsmon watches the Eaton through upsd on the hosting box and shuts the Mac down after two
# minutes on battery, or when the hosting box announces a forced shutdown.
# No root needed: Homebrew's upsmon runs as the logged-in user and shuts down through the
# existing passwordless sudo rule for /sbin/shutdown.
#   agent-loops/ups-nut/secondary-macos/install-launchd.sh --password-stdin   (first install)
#   agent-loops/ups-nut/secondary-macos/install-launchd.sh                    (refresh, keeps the password)
# The password is UPSMON_SECONDARY_PASSWORD from /etc/jud/ups-nut.secrets on the hosting box.
set -euo pipefail
export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"
if [[ "$(id -un)" != "jamesphoenix" ]]; then
  echo "The UPS client is Mac Studio only (the MacBook has its own battery)." >&2
  exit 1
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
STATE="$ROOT_DIR/state/ups-nut"
# shellcheck disable=SC1091
. "$SCRIPT_DIR/../settings.env"

password=''
case "${1:-}" in
  --password-file) password="$(head -n 1 "${2:?file}")" ;;
  --password-stdin) IFS= read -r password ;;
  '') password="$(sed -n 's/^MONITOR .* upsmon_secondary \([^ ]*\) secondary$/\1/p' "$STATE/etc/upsmon.conf" 2>/dev/null || true)" ;;
  *) echo "unknown option $1" >&2; exit 1 ;;
esac
[[ "$password" =~ ^[A-Za-z0-9]{16,}$ ]] || { echo 'No valid secondary password given or stored.' >&2; exit 1; }

command -v upsmon >/dev/null || HOMEBREW_NO_AUTO_UPDATE=1 brew install nut
UPSMON="$(command -v upsmon)"
sudo -n -l /sbin/shutdown >/dev/null 2>&1 \
  || { echo 'refusing: no passwordless sudo for /sbin/shutdown (expected /etc/sudoers.d/reboot-nopasswd), the Mac could not shut itself down' >&2; exit 1; }
[[ "$(pmset -g | awk '$1 == "autorestart" {print $2}')" == 1 ]] \
  || echo 'WARNING: pmset autorestart is not 1, the Mac will not start by itself when power returns (sudo pmset -a autorestart 1)'

umask 077
mkdir -p "$STATE/etc" "$STATE/run"
chmod 755 "$SCRIPT_DIR/shutdown.sh" "$SCRIPT_DIR/notify.sh" "$SCRIPT_DIR/event.sh"
cat > "$STATE/etc/upsmon.conf" <<CONF
# Managed by agent-scripts (agent-loops/ups-nut/secondary-macos/install-launchd.sh).
# Secondary: fed by the Eaton, told what to do by the hosting box. If the UPS was on battery when
# the hosting box stopped answering, upsmon treats it as critical after DEADTIME and shuts down.
RUN_AS_USER $(id -un)
MONITOR $UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT 1 upsmon_secondary $password secondary
MINSUPPLIES 1
SHUTDOWNCMD "$SCRIPT_DIR/shutdown.sh"
NOTIFYCMD "$SCRIPT_DIR/notify.sh"
POLLFREQ 5
POLLFREQALERT 5
DEADTIME 25
POWERDOWNFLAG "$STATE/run/killpower"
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
chmod 600 "$STATE/etc/upsmon.conf"
cat > "$STATE/etc/upssched.conf" <<CONF
# Managed by agent-scripts (ups-nut). The Mac shuts down after
# $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS seconds on battery so the battery lasts for the hosting box.
CMDSCRIPT $SCRIPT_DIR/event.sh
PIPEFN $STATE/run/upssched.pipe
LOCKFN $STATE/run/upssched.lock
AT ONBATT * START-TIMER onbatt-shutdown $SECONDARY_ON_BATTERY_SHUTDOWN_SECONDS
AT ONLINE * CANCEL-TIMER onbatt-shutdown
CONF
chmod 600 "$STATE/etc/upssched.conf"
rm -f "$STATE/run/upssched.pipe" "$STATE/run/upssched.lock"
for log in "$STATE/launchd.out.log" "$STATE/launchd.err.log"; do
  [[ -f "$log" && "$(wc -c < "$log")" -gt 5242880 ]] && : > "$log"
done

python3 - "$UPSMON" "$STATE" <<'PY'
import os
import plistlib
import subprocess
import sys
from pathlib import Path
upsmon, state = sys.argv[1], Path(sys.argv[2])
label = 'com.jud.ups-nut'
path = Path.home() / 'Library/LaunchAgents' / f'{label}.plist'
data = {
    'Label': label,
    'ProgramArguments': [upsmon, '-F'],
    'EnvironmentVariables': {
        'NUT_CONFPATH': str(state / 'etc'), 'NUT_STATEPATH': str(state / 'run'), 'NUT_ALTPIDPATH': str(state / 'run'),
        'NUT_QUIET_INIT_UPSNOTIFY': 'true',
        'PATH': '/opt/homebrew/bin:/opt/homebrew/sbin:/usr/bin:/bin:/usr/sbin:/sbin',
    },
    'RunAtLoad': True,
    'KeepAlive': True,
    'ThrottleInterval': 30,
    'ProcessType': 'Background',
    'StandardOutPath': str(state / 'launchd.out.log'),
    'StandardErrorPath': str(state / 'launchd.err.log'),
}
with path.open('wb') as handle:
    plistlib.dump(data, handle)
path.chmod(0o600)
domain = f'gui/{os.getuid()}'
subprocess.run(['launchctl', 'bootout', f'{domain}/{label}'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.run(['launchctl', 'bootstrap', domain, str(path)], check=True)
subprocess.run(['launchctl', 'enable', f'{domain}/{label}'], check=True)
print('Installed UPS client:', label)
PY

for attempt in 1 2 3 4 5 6; do upsc "$UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT" ups.status >/dev/null 2>&1 && break; sleep 3; done
echo "UPS status seen from the Mac Studio: $(upsc "$UPS_NAME@$PRIMARY_ADDRESS:$PRIMARY_PORT" ups.status 2>/dev/null || echo 'NOT REACHABLE')"
launchctl print "gui/$(id -u)/com.jud.ups-nut" 2>/dev/null | grep -E '^\s+(state|pid|last exit code) =' || echo 'agent is NOT loaded'
[[ -e "$STATE/dry-run" ]] && echo "WARNING: $STATE/dry-run exists, a real outage would not shut the Mac down"
exit 0
