# Recurring Job Prompts

Store longer multi-line prompts for recurring Grokbot tasks, T3 scheduled tasks, T3 workflows, and cron jobs here as `<job-id>.md`, and reference them from `../recurring-jobs.json` using `"promptFile": "prompts/<job-id>.md"`.

Keeping prompts in plain Markdown alongside `recurring-jobs.json` (model, schedule, connectors, and single active host) makes moving a job between `grokbot`, `t3-task`, `t3-workflow`, and `cron` a one-step migration with zero vendor lock-in.

Rules:
- Never hardcode `/Users/jamesaphoenix` or `/Users/jamesphoenix` paths (use `$HOME` or repo-relative paths).
- Never put plaintext secrets, API keys, or `ANTHROPIC_API_KEY` instructions in prompt files (reference 1Password `op://` item names only).
