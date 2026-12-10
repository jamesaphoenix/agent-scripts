# toolchain-daily

Daily self-update of Node, uv, Python, the agent CLIs and Homebrew metadata on each machine.
Each machine updates itself; nothing here SSHes between hosts. The logic lives in dotfiles
(`bin/toolchain-daily`, `bin/sync-toolchain`, `bin/sync-agent-clis`, `bin/sync-brew`, pins in
`toolchain/versions.env`); this directory only holds the schedulers.

| Machine | Scheduler | Install |
|---|---|---|
| MacBook Pro, Mac Studio | LaunchAgent `com.jud.toolchain-daily`, 04:30 local (registered in `launchd-tasks/registry.json`) | `bash agent-loops/toolchain-daily/install-launchd.sh` |
| A Series CI, A Series Hosting | systemd user timer `toolchain-daily.timer`, 04:30 +/- 15 min, `Persistent=true` | `bash agent-loops/toolchain-daily/install-systemd.sh` |

The job never runs `install.sh`, never needs secrets, and never restarts sessions, MCP servers,
runners or containers. Log: `~/.local/state/jud/toolchain-daily.log` (last 500 lines).
Linux needs `loginctl enable-linger $USER` (root) to fire without a login session.

Disable: `launchctl bootout gui/$(id -u)/com.jud.toolchain-daily` (macOS) or
`systemctl --user disable --now toolchain-daily.timer` (Linux).
