# Centralized T3 Code Workflows & Recurring AI Jobs

`agent-scripts/workflows/` is the **single source of truth** for:
1. **Durable T3 Code workflow files** (`*.ts`, `*.mts`, `*.js`, `*.mjs`) and their single-machine ownership in `registry.json`.
2. **All recurring AI jobs** across `grokbot`, `t3-task`, `t3-workflow`, and `cron` (launchd/crontab/systemd) in `recurring-jobs.json` (plus long prompts in `prompts/<job-id>.md` and the generated overview in `RECURRING-JOBS.md`).

Keeping every recurring job's **prompt, model, recommended connectors, schedule, runner, and single active machine** in git prevents double-firing across machines and makes moving a job between `grokbot`, `t3-task`, `t3-workflow`, and `cron` effortless with zero vendor lock-in.

## Files

| File | Purpose |
|---|---|
| `registry.json` | Maps each durable T3 workflow file (`*.ts`) to exactly one machine (`macbook-pro` or `mac-studio`) |
| `recurring-jobs.json` | Manual registry of every recurring `grokbot`, `t3-task`, `t3-workflow`, and `cron` job (prompt/promptFile, model, connectors, schedule, runner, host) |
| `prompts/<job-id>.md` | Portable Markdown prompts referenced via `"promptFile"` in `recurring-jobs.json` |
| `RECURRING-JOBS.md` | Auto-generated summary table (`./sync-workflows.py --sync-table`) |
| `sync-workflows.py` | Validates both registries, atomically copies T3 workflow code into `~/.t3/workflows/`, audits both Macs over SSH, and handles migrations |

## Example `recurring-jobs.json` entry

```json
{
  "octospark-morning-sentry-triage": {
    "runner": "grokbot",
    "machine": "grokbot-cloud",
    "enabled": true,
    "schedule": "0 8 * * 1-5 Europe/London",
    "project": "octospark",
    "model": "claude-sonnet-5-5",
    "fallbackModel": "gpt-6-luna",
    "connectors": ["sentry-cli", "github", "grokbot-gateway"],
    "promptFile": "prompts/octospark-morning-sentry-triage.md",
    "delegatesTo": "t3-code",
    "delivery": "grokbot-chat",
    "purpose": "Triage overnight Sentry errors and delegate fixes to T3 Code"
  }
}
```

## Lifecycle: create, promote, or migrate across Grokbot / T3 / Cron

1. **When creating any Grokbot recurring task, T3 scheduled task, T3 workflow, or scheduled cron job:**
   - Record it in `recurring-jobs.json` (put multi-line prompts in `prompts/<job-id>.md`) with its `runner` (`grokbot` | `t3-task` | `t3-workflow` | `cron`), single `machine`, `schedule` (with timezone), `model`, `connectors`, and `purpose`.
   - If it also has durable T3 workflow code (`<name>.ts`), register the file in `registry.json` and link `"workflowFile": "<name>.ts"`.
   - Regenerate the table, validate, commit, and push:
     ```bash
     ./workflows/sync-workflows.py --sync-table
     ./workflows/sync-workflows.py --apply --fleet
     ./workflows/sync-workflows.py --audit --fleet
     ```
2. **When moving a job between runners (`grokbot` <-> `t3-task` <-> `t3-workflow` <-> `cron`) or machines (`macbook-pro` -> `mac-studio`):**
   ```bash
   ./workflows/sync-workflows.py --migrate-job <job-id> --runner t3-workflow --job-machine mac-studio
   ./workflows/sync-workflows.py --set-owner <name>.ts mac-studio   # if durable workflow file
   ./workflows/sync-workflows.py --apply --fleet
   ./workflows/sync-workflows.py --audit --fleet
   ```
   Disable the schedule on the old runner/machine first, enable it on the new one using the exact saved prompt, model, and connectors, then commit and push `agent-scripts`.

## Commands

```bash
./workflows/sync-workflows.py --list-jobs          # show every recurring job, runner, host, model, connectors
./workflows/sync-workflows.py --sync-table         # regenerate RECURRING-JOBS.md
./workflows/sync-workflows.py --dry-run --fleet    # preview T3 workflow sync across both Macs
./workflows/sync-workflows.py --apply --fleet      # atomically sync ~/.t3/workflows/ on both Macs
./workflows/sync-workflows.py --audit --fleet      # validate both registries + prove zero duplicate workflows
./workflows/sync-workflows.py --migrate-job <id> --runner t3-task --job-machine mac-studio
```
