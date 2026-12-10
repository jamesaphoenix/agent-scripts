#!/usr/bin/env bash
# Install the daily toolchain self-update as a systemd USER timer (Linux, no sudo).
# Needs `loginctl enable-linger $USER` (root-only on some boxes) for the timer to fire without
# an open login session; this script reports the linger state but never enables it.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOTFILES_DIR="${DOTFILES_DIR:-$HOME/Desktop/projects/just-understanding-data/dotfiles}"
UNIT_DIR="$HOME/.config/systemd/user"

[ -x "$DOTFILES_DIR/bin/toolchain-daily" ] || { echo "missing $DOTFILES_DIR/bin/toolchain-daily (pull dotfiles first)" >&2; exit 1; }
mkdir -p "$UNIT_DIR" "$HOME/.local/state/jud"
for unit in toolchain-daily.service toolchain-daily.timer; do
  sed "s#@DOTFILES_DIR@#$DOTFILES_DIR#g" "$SCRIPT_DIR/$unit" > "$UNIT_DIR/$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now toolchain-daily.timer
systemctl --user list-timers toolchain-daily.timer --no-pager
echo "linger: $(loginctl show-user "$USER" -p Linger 2>/dev/null || echo unknown)"
echo "run now:  systemctl --user start toolchain-daily.service"
echo "log:      $HOME/.local/state/jud/toolchain-daily.log"
echo "disable:  systemctl --user disable --now toolchain-daily.timer"
