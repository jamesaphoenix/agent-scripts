# Recurring AI Jobs Registry

Generated from `recurring-jobs.json` by `./sync-workflows.py --sync-table`. Edit `recurring-jobs.json` (and `prompts/<id>.md` for long prompts), then regenerate rather than hand-editing this file.

## Active Jobs

_No enabled recurring jobs registered yet._

## Paused / Draft Jobs

| Job ID | Runner | Machine | Schedule | Model | Connectors | Prompt | Purpose |
|---|---|---|---|---|---|---|---|
| `smartcub-ads-value-tuner` | `grokbot` | `grokbot-cloud` | 0 9 * * 1 Europe/London | `claude-sonnet-5-5 (fallback: gpt-6-luna)` | grokbot-gateway, Mac Studio Tailscale SSH, Google Ads REST via apply_values.py | `prompts/smartcub-ads-value-tuner.md` | Review per-platform Smart Cub funnel rates and tune eligible Google Ads conversion values when tracking and sample sizes support a change |
