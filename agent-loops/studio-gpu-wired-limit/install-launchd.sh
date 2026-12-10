#!/bin/bash
set -euo pipefail

label=com.jud.studio-gpu-wired-limit
service="system/$label"
source_plist="$(cd "$(dirname "$0")" && pwd)/$label.plist"
installed_plist="/Library/LaunchDaemons/$label.plist"
setting=iogpu.wired_limit_mb
assignment="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:2' "$source_plist")"
limit_mib="${assignment#"$setting="}"

/usr/bin/plutil -lint "$source_plist"
if [[ "$(/usr/sbin/sysctl -n hw.model)" != "Mac16,9" || "$(/usr/sbin/sysctl -n hw.memsize)" != "137438953472" ]]; then
    echo "This setting is for the 128 GiB M4 Max Mac Studio." >&2
    exit 1
fi
if [[ "$assignment" != "$setting=$limit_mib" || ! "$limit_mib" =~ ^[0-9]+$ ]]; then
    echo "Invalid GPU limit in $source_plist" >&2
    exit 1
fi

if [[ -f "$installed_plist" ]] && /usr/bin/cmp -s "$source_plist" "$installed_plist" \
    && [[ "$(/usr/bin/stat -f '%u:%g:%OLp' "$installed_plist")" == "0:0:644" ]] \
    && /bin/launchctl print "$service" >/dev/null 2>&1 \
    && [[ "$(/usr/sbin/sysctl -n "$setting")" == "$limit_mib" ]]; then
    echo "$service is installed, $setting=$limit_mib"
    exit 0
fi

/usr/bin/sudo /usr/bin/install -o root -g wheel -m 0644 "$source_plist" "$installed_plist"
if /bin/launchctl print "$service" >/dev/null 2>&1; then
    /usr/bin/sudo /bin/launchctl bootout "$service"
fi
/usr/bin/sudo /bin/launchctl enable "$service"
/usr/bin/sudo /bin/launchctl bootstrap system "$installed_plist"
for ((attempt=0; attempt<20; attempt++)); do
    if [[ "$(/usr/sbin/sysctl -n "$setting")" == "$limit_mib" ]]; then
        /bin/launchctl print "$service" >/dev/null
        /usr/sbin/sysctl "$setting"
        exit 0
    fi
    /bin/sleep 0.25
done
echo "$label has not applied $assignment. Inspect launchctl print $service." >&2
exit 1
