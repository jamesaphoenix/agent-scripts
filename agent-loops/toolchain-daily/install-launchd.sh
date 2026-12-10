#!/usr/bin/env bash
# Install the daily toolchain self-update as a per-user LaunchAgent (macOS, 04:30 local;
# launchd fires a missed slot on the next wake). Runs dotfiles bin/toolchain-daily.
set -euo pipefail

LABEL="${TOOLCHAIN_DAILY_LABEL:-com.jud.toolchain-daily}"
DOTFILES_DIR="${DOTFILES_DIR:-$HOME/Desktop/projects/just-understanding-data/dotfiles}"
STATE_DIR="$HOME/.local/state/jud"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/${LABEL}.plist"

[ -x "$DOTFILES_DIR/bin/toolchain-daily" ] || { echo "missing $DOTFILES_DIR/bin/toolchain-daily (pull dotfiles first)" >&2; exit 1; }
mkdir -p "$PLIST_DIR" "$STATE_DIR"

cat >"$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>${DOTFILES_DIR}/bin/toolchain-daily</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>4</integer>
    <key>Minute</key>
    <integer>30</integer>
  </dict>
  <key>RunAtLoad</key>
  <false/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>StandardOutPath</key>
  <string>${STATE_DIR}/toolchain-daily.launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${STATE_DIR}/toolchain-daily.launchd.err.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>${HOME}/.local/bin:${HOME}/.npm-global/bin:${HOME}/.local/opt/node24/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>${HOME}</string>
  </dict>
</dict>
</plist>
PLIST

uid="$(id -u)"
launchctl bootout "gui/${uid}/${LABEL}" >/dev/null 2>&1 || true
launchctl bootstrap "gui/${uid}" "$PLIST_PATH"
launchctl enable "gui/${uid}/${LABEL}"

echo "Installed ${LABEL}"
echo "  plist:    ${PLIST_PATH}"
echo "  daily:    04:30 local (missed slot fires on next wake)"
echo "  log:      ${STATE_DIR}/toolchain-daily.log"
echo "  run now:  launchctl kickstart gui/${uid}/${LABEL}"
echo "  disable:  launchctl bootout gui/${uid}/${LABEL}"
