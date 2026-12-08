#!/bin/bash
# upsmon SHUTDOWNCMD on the Mac Studio. upsmon runs here as the logged-in user, so the shutdown
# goes through the passwordless sudo rule for /sbin/shutdown (/etc/sudoers.d/reboot-nopasswd).
# `-u` is macOS's UPS mode: the system halts cleanly but leaves the power on for five minutes so
# the UPS can cut it. Losing AC while still "on" is what makes the Mac start again by itself when
# power returns (pmset autorestart 1). Dry run: state/ups-nut/dry-run makes it log only.
set -u
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
state="$(cd "$(dirname "$0")/../../.." && pwd)/state/ups-nut"
log() { printf '%s shutdown: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$state/events.log"; logger -t jud-ups-shutdown -- "$*"; }
if [[ -e "$state/dry-run" ]]; then
  log 'DRY RUN: would run sudo -n /sbin/shutdown -h -u now. Restart the agent afterwards.'
  exit 0
fi
log 'forced shutdown on UPS request: halting (UPS mode)'
sync
sudo -n /sbin/shutdown -h -u now 'UPS forced shutdown' || { log 'ERROR: UPS-mode shutdown refused, trying a plain halt'; sudo -n /sbin/shutdown -h now; }
