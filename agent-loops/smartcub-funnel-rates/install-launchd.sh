#!/bin/bash
set -euo pipefail
umask 077

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

if [[ "$(id -un)" != jamesphoenix || "$(scutil --get LocalHostName)" != Jamess-Mac-Studio ]]; then
  echo 'Install the Smart Cub funnel rates task as the Mac Studio user.' >&2
  exit 1
fi

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKOUT="${SMARTCUB_FUNNEL_RATES_CHECKOUT:-$HOME/projects/smart-cub-learning-funnel-rates}"
if ! CHECKOUT="$(cd -P "$CHECKOUT" 2>/dev/null && pwd)" || [[ "$CHECKOUT" != "$HOME/projects/"* ]] ||
   [[ ! -f "$CHECKOUT/ops/marketing/funnel-rates/rates.py" ]]; then
  echo 'Deploy rates.py in the dedicated Studio checkout before installing this task.' >&2
  exit 1
fi

LABEL=com.jud.smartcub-funnel-rates
STATE_DIR="$HOME/.local/state/smartcub-funnel-rates"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/$LABEL.plist"
DOMAIN="gui/$(id -u)"

mkdir -p "$STATE_DIR" "$PLIST_DIR"
chmod 700 "$STATE_DIR"
temporary_plist="$(mktemp "$PLIST_DIR/.$LABEL.XXXXXX")"
trap 'rm -f "$temporary_plist"' EXIT

python3.14 - "$SCRIPT_DIR" "$CHECKOUT" "$STATE_DIR" "$LABEL" "$temporary_plist" <<'PY'
import plistlib
import sys
from pathlib import Path

script_dir, checkout, state_dir, label, output = sys.argv[1:]
with (Path(script_dir) / f"{label}.plist").open("rb") as template:
    config = plistlib.load(template)
config["ProgramArguments"][1:] = [f"{script_dir}/run.sh", checkout]
config["StandardOutPath"] = f"{state_dir}/launchd.out.log"
config["StandardErrorPath"] = f"{state_dir}/launchd.err.log"
with Path(output).open("wb") as rendered:
    plistlib.dump(config, rendered)
PY

plutil -lint "$temporary_plist"
mv -f "$temporary_plist" "$PLIST_PATH"
launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
launchctl enable "$DOMAIN/$LABEL"
launchctl bootstrap "$DOMAIN" "$PLIST_PATH"
echo "Installed $LABEL for 06:00 Studio local time."
