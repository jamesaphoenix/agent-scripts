# Smart Cub funnel rates on Mac Studio

`com.jud.smartcub-funnel-rates` is scheduled for 06:00 daily in the Studio's local timezone. The wrapper runs `ops/marketing/funnel-rates/rates.py --output-dir <directory>` from a dedicated Smart Cub release checkout. The collector owns the read-only queries and snapshot writes.

The output directory is `~/.local/state/smartcub-funnel-rates`. It holds `latest.json` and dated files at `snapshots/<YYYY-MM-DD>.json`. The wrapper sets both directories to mode `700`, uses umask `077` and records collector status only. Launchd writes its logs under the same private state root. The weekly Grokbot draft points to `latest.json` over authenticated Studio SSH. The aggregate files stay on the Studio, and the bot, SSH access, models and delivery channel require confirmation before the weekly job is enabled.

## Deploy and verify the collector

1. On the Studio as `jamesphoenix`, use an isolated agent-scripts deploy checkout at `~/projects/agent-scripts-smartcub-funnel-rates` and a Smart Cub checkout at `~/projects/smart-cub-learning-funnel-rates`. Check out the reviewed revisions. If staging has yet to receive `rates.py`, use a reviewed release candidate ref in the dedicated checkout or in a second isolated checkout at `~/projects/smart-cub-learning-funnel-rates-candidate`. Use that exact path for both verification and installation. Transfer an unpublished reviewed commit with a Git bundle if needed.
2. Confirm Python 3.14, `op`, the cached 1Password service account and the collector's documented production read-only access from that Studio login. The release candidate's DB reader uses batch-mode SSH to the hosting box and a read-only transaction inside its production container. Verify that path in the collector run from the Studio. Use the same checkout and dependencies as launchd.

   ```bash
   checkout="$HOME/projects/smart-cub-learning-funnel-rates"
   git -C "$checkout" rev-parse HEAD
   git -C "$checkout" status --short
   test -f "$checkout/ops/marketing/funnel-rates/rates.py"
   bash scripts/cache-op-service-account-token.sh --check
   env -u OP_SERVICE_ACCOUNT_TOKEN /bin/bash agent-loops/smartcub-funnel-rates/run.sh "$checkout"
   ```

3. Confirm the process succeeded, the expected production inputs were available, and both a dated snapshot and `latest.json` were freshly written. Inspect aggregate schema and source coverage locally and record the verified Smart Cub commit in the release handoff. Keep credentials, raw provider responses and personal data out of the handoff.

## Install the single daily task after verification

The launchd registry entry ships disabled. After review and the successful Studio check, enable only `smartcub-funnel-rates` in `launchd-tasks/registry.json`, refresh its generated table and deploy that reviewed revision to the isolated agent-scripts checkout. For a scoped file deploy, transfer `agent-loops/smartcub-funnel-rates/`, `launchd-tasks/registry.json`, `scripts/install-launchd-tasks.sh`, `scripts/cache-op-service-account-token.sh` and `lib/op-service-account-env.sh` into that dedicated directory, preserving paths and executable modes. The general Studio deploy script targets shared copies by default.

From the isolated agent-scripts checkout on the Studio, keep `checkout` set to the source directory verified above and run:

```bash
SMARTCUB_FUNNEL_RATES_CHECKOUT="$checkout" bash scripts/install-launchd-tasks.sh --task smartcub-funnel-rates --dry-run
SMARTCUB_FUNNEL_RATES_CHECKOUT="$checkout" bash scripts/install-launchd-tasks.sh --task smartcub-funnel-rates
bash scripts/install-launchd-tasks.sh --task smartcub-funnel-rates --status
```

The plist starts on the calendar schedule. After the first scheduled run, check the launchd exit status and the new aggregate snapshot. For rollback, disable and boot out only `gui/$(id -u)/com.jud.smartcub-funnel-rates`, remove its plist in `~/Library/LaunchAgents`, and set this registry entry back to `false`. Retain the snapshots.
