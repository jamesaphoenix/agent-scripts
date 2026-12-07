#!/bin/bash
# upssched CMDSCRIPT on the Mac Studio. When the on-battery timer fires, shut the Mac down to
# leave the battery to the hosting box (shutdown.sh, the same command upsmon uses).
here="$(cd "$(dirname "$0")" && pwd)"
state="$(cd "$here/../../.." && pwd)/state/ups-nut"
printf '%s timer: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${1:-unknown}" >> "$state/events.log"
[[ "${1:-}" == onbatt-shutdown ]] && exec "$here/shutdown.sh"
exit 0
