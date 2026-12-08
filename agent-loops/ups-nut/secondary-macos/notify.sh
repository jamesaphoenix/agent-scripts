#!/bin/bash
# upsmon NOTIFYCMD on the Mac Studio: keeps a readable event log next to the launchd logs, then
# hands the event to upssched, which runs the on-battery timer (state/ups-nut/etc/upssched.conf).
# upsmon passes the message as $1 and the event type in NOTIFYTYPE.
state="$(cd "$(dirname "$0")/../../.." && pwd)/state/ups-nut"
printf '%s %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${NOTIFYTYPE:-EVENT}" "${1:-}" >> "$state/events.log"
exec /opt/homebrew/sbin/upssched "${1:-}"
