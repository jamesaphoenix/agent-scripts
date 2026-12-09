# Centralized T3 Code Workflows

`agent-scripts/workflows/` is the **single source of truth** for durable T3 Code workflow files (`*.ts`, `*.mts`, `*.js`, `*.mjs`), and `registry.json` enforces **single-machine ownership** so a workflow is never enabled on both the MacBook Pro and Mac Studio at the same time.

## Why single-machine ownership matters

Each T3 Code server loads every workflow file in its own `~/.t3/workflows/` directory. If the same scheduled or triggered workflow lives in `~/.t3/workflows/` on both `macbook-pro` and `mac-studio`, it fires twice (duplicate PRs, duplicate messages, double API spend).

`sync-workflows.py`:
- Copies assigned workflows **atomically** (never symlinks into `~/Desktop`, avoiding macOS TCC prompts under Mac Studio's LaunchAgent).
- Automatically **removes** any workflow from a machine when its `"machine"` owner changes or `"enabled"` becomes `false`.
- Fails `--audit` if a workflow exists on more than one machine, is unregistered, has hardcoded `/Users/jamesaphoenix` or `/Users/jamesphoenix` paths, or contains inline secrets / `ANTHROPIC_API_KEY`.

## Lifecycle: author locally, promote to Mac Studio

1. Add `<name>.ts` in `agent-scripts/workflows/` (use `os.homedir()` / `process.env.HOME`, never hardcoded user paths).
2. Register it in `registry.json` with `"machine": "macbook-pro"`, `"enabled": true`, `"trigger"`, `"schedule"`, `"project"`, and `"purpose"`.
3. Sync locally and test on MacBook Pro:
   ```bash
   ./workflows/sync-workflows.py --apply
   t3 workflow start <name> --key test-1
   ```
4. Promote to Mac Studio once verified:
   ```bash
   ./workflows/sync-workflows.py --set-owner <name>.ts mac-studio
   ./workflows/sync-workflows.py --apply --fleet
   ./workflows/sync-workflows.py --audit --fleet
   ```
5. Disable any corresponding T3 Schedule or Grokbot schedule targeting `macbook-pro`, and enable it on `mac-studio`.
6. Commit and push `agent-scripts`.

## Commands

```bash
./workflows/sync-workflows.py --dry-run            # preview local changes
./workflows/sync-workflows.py --apply              # sync this machine's ~/.t3/workflows/
./workflows/sync-workflows.py --apply --fleet      # sync both MacBook Pro and Mac Studio over SSH
./workflows/sync-workflows.py --audit              # verify this machine matches registry.json
./workflows/sync-workflows.py --audit --fleet      # verify both Macs and prove zero duplicate workflows
./workflows/sync-workflows.py --set-owner foo.ts mac-studio
./workflows/sync-workflows.py --disable foo.ts
```
