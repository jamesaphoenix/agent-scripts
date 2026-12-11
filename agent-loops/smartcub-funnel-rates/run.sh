#!/bin/bash
set +x
set -euo pipefail
umask 077

export PATH="$HOME/.local/bin:$HOME/.local/opt/node24/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECKOUT="${1:-$HOME/projects/smart-cub-learning-funnel-rates}"
STATE_DIR="$HOME/.local/state/smartcub-funnel-rates"
SNAPSHOT_DIR="$STATE_DIR/snapshots"
RATES_SCRIPT="ops/marketing/funnel-rates/rates.py"

if ! cd -P "$CHECKOUT" 2>/dev/null || [[ "$PWD" != "$HOME/projects/"* ]] || [[ ! -f "$RATES_SCRIPT" ]]; then
  echo 'Smart Cub funnel rates: deploy rates.py in the dedicated Studio checkout first.' >&2
  exit 1
fi

if ! command -v python3.14 >/dev/null || ! command -v op >/dev/null; then
  echo 'Smart Cub funnel rates: Python 3.14 and the 1Password CLI are required.' >&2
  exit 1
fi

mkdir -p "$SNAPSHOT_DIR"
chmod 700 "$STATE_DIR" "$SNAPSHOT_DIR"

# shellcheck source=../../lib/op-service-account-env.sh
source "$SCRIPT_DIR/../../lib/op-service-account-env.sh"
agent_scripts_export_op_service_account --required

# The collector may report upstream errors. Keep only status in launchd logs.
if python3.14 "$RATES_SCRIPT" --output-dir "$STATE_DIR" >/dev/null 2>&1; then
  echo 'Smart Cub funnel rates: collector finished successfully.'
else
  status=$?
  echo "Smart Cub funnel rates: collector exited with status $status." >&2
  exit "$status"
fi
