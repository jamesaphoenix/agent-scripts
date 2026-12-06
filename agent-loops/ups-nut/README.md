# UPS shutdown (Eaton 3P 1300 + NUT)

One Eaton 3P 1300 (1300 VA) feeds the hosting box, the CI box and the Mac Studio. Its USB cable
goes to the hosting box, which is the NUT primary. On a power cut every machine shuts down cleanly,
the UPS cuts and later restores its outlets, and everything starts again on its own. While the
hosting box is down, production is served by the Hetzner standby (second load-balancer origin for
both applications); staging is simply down.

| Machine | Role | What runs |
|---|---|---|
| Hosting box `jamesaphoenix-ai-series-hosting` (`100.89.165.104`) | primary | `nut-driver@eaton` (usbhid-ups), `upsd` on loopback and the Tailscale address port 3493, `upsmon` (primary), `upssched` |
| CI box `jamesaphoenix-ai-series-ci-server` (`100.124.34.45`) | secondary | `upsmon` (`nut-monitor.service`) |
| Mac Studio (`100.77.197.1`) | secondary | Homebrew `upsmon` as launchd agent `com.jud.ups-nut` |

The MacBook is not a client: it has its own battery.

## What happens on a power cut

Everything is set in `settings.env` (installed as `/etc/nut/jud-ups.env`).

1. Mains fails. The UPS goes on battery; `upsmon` on the hosting box starts a 300 second timer
   (`upssched`) and an email is queued (best effort: the internet may be down too).
2. Power back within 300 seconds: the timer is cancelled and nothing else happens.
3. Still on battery after 300 seconds (or the UPS reports low battery at 30% at any point):
   the hosting box sets the forced shutdown flag on `upsd`.
4. Within about 5 seconds both secondaries see it and shut down:
   - CI box: `systemctl poweroff` (systemd stops the runners and Docker).
   - Mac Studio: `sudo -n /sbin/shutdown -h -u now`. UPS mode halts cleanly but keeps the power
     on for five minutes, so the Mac loses AC while "on" and starts again when power returns.
5. The hosting box runs `jud-ups-shutdown`:
   - `stacks.py stop`: containers stop in order, each with its own signal and grace period:
     tunnels first (Cloudflare drops the origin at once and the Hetzner standby serves
     production), then APIs/MCP/workers, then Redis/proxies/model servers, then the staging
     Postgres containers, then the collector. Each project owns its plan in
     `/etc/jud/ups-shutdown.d/` (below).
   - waits up to 120 seconds until both secondaries stop answering;
   - `systemctl poweroff`.
6. At the very end of its shutdown the hosting box tells the UPS to cut the outlets after 40
   seconds and restore them 60 seconds later, once mains is present (`nutshutdown`, shipped by
   the NUT package). This happens even if mains came back during the shutdown, so no machine is
   left powered off with the power on.
7. When the outlets come back every machine starts (see Requirements). On the hosting box Docker
   restarts the `always` containers and `jud-ups-resume.service` starts everything the shutdown
   stopped, including the `unless-stopped` tunnels that Docker would leave down.
   `jud-stack-check` then verifies the stacks as after any reboot.

A typical run takes about three minutes from the forced shutdown to the outlet cut. The battery
holds this load for 40 to 100 minutes, so the 300 second wait costs about a tenth of the charge.

If the hosting box is unreachable while the UPS is on battery, each secondary shuts itself down
after 25 seconds (`DEADTIME`). If the UPS never cuts the outlets (failed command), the hosting box
reboots 75 seconds after asking, rather than staying off.

## Requirements outside this repository

- **Firmware on both MinisForum boxes: restore on AC power loss = Power On** (not "Last State",
  not "Off"). Without it the CI box stays off after the outlets return. Check it at the first
  real test.
- Mac Studio: `pmset -g | grep autorestart` is 1, auto-login is on (launchd agents need the
  session), and `/etc/sudoers.d/reboot-nopasswd` allows `/sbin/shutdown` without a password. The
  installer refuses without the sudo rule.
- The three machines and the network switch between them must be on the UPS's **battery**
  outlets. If the switch loses power at the cut, the secondaries never hear the forced shutdown.
- Clients talk to `upsd` over Tailscale (direct LAN path between the three machines). An
  established path keeps working without the internet.

## Shutdown plans (owned by the application repositories)

`stacks.py` reads every `*.json` in `/etc/jud/ups-shutdown.d/`:

```json
{"version": 1, "project": "octospark",
 "phases": {"ingress": ["jud-octospark-*-tunnel"], "app": ["octospark-*-api-*"]}}
```

Phases run in the order `ingress`, `app`, `support`, `data`, `telemetry` across all projects.
Patterns are globs on container names. `host.json` (the collector) comes from this directory;
`octospark.json` and `trace-learn.json` come from `deploy/minisforum/ups-shutdown-plan.json` in the
Octospark and Smart Cub repositories:

```sh
sudo install -m 644 deploy/minisforum/ups-shutdown-plan.json /etc/jud/ups-shutdown.d/<project>.json
sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/stacks.py plan   # nothing may be "unplanned"
```

A new container that no plan matches is still stopped by systemd at power-off, just not in order.

## Checks and alerts

- `jud-ups-check.timer` (every 5 minutes, hosting box): units active, UPS answering, `upsd`
  listening on the Tailscale address (restarts `nut-server` once if the address appeared late),
  both secondaries connected, no battery-replacement flag, no leftover dry-run or power-down
  flag. A problem on two consecutive runs emails through `jud-host-alert@`.
- `jud-ups-notify.path`: emails power events (on battery, back on mains, forced shutdown, lost
  UPS communication, battery replacement) with the host alert credentials.
- By hand:

```sh
upsc eaton@localhost                       # all UPS variables (status OL = mains, OB = battery)
upsc -c eaton@localhost                    # connected clients
sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/ups-check.py --report
journalctl -t jud-ups-event -t jud-ups-shutdown -n 50
cat /var/lib/jud-ups/events/log
# Mac Studio
tail ~/agent-runtime/just-understanding-data/agent-scripts/state/ups-nut/events.log
```

## Install

The upsd passwords are generated on the hosting box into `/etc/jud/ups-nut.secrets` (root only)
and never printed. All three installers are idempotent.

```sh
# 1. Hosting box (sudo: op://api-keys/A Series Hosting sudo/password)
sudo agent-loops/ups-nut/primary/install-primary.sh
# 2. CI box (sudo: op://api-keys/A Series sudo/password); the password is the
#    UPSMON_SECONDARY_PASSWORD value from the hosting box's secrets file, passed on stdin
sudo agent-loops/ups-nut/secondary-linux/install-secondary.sh --password-stdin
# 3. Mac Studio, as jamesphoenix (no root): rsync this directory into the runtime checkout, then
agent-loops/ups-nut/secondary-macos/install-launchd.sh --password-stdin
```

Rerun an installer without a password option to refresh it. Changing a timing: edit
`settings.env`, rerun the primary installer (it restarts NUT; the outlets stay on), then the
secondaries.

## Rehearsal without shutting anything down

Dry-run flags make the three shutdown commands log instead of act. The whole signalling chain
still runs for real: timer, forced shutdown flag, both secondaries reacting.

```sh
sudo touch /etc/nut/jud-ups-dry-run        # hosting box AND CI box
touch ~/agent-runtime/just-understanding-data/agent-scripts/state/ups-nut/dry-run   # Mac Studio
# hosting box: fake the on-battery event exactly as upsmon raises it, then wait 300 s
sudo -u nut env NOTIFYTYPE=ONBATT UPSNAME=eaton@localhost /usr/sbin/upssched rehearsal
journalctl -f -t jud-ups-event -t jud-ups-shutdown
```

Afterwards the forced shutdown flag is latched in `upsd` and the Linux `upsmon` processes have
exited. Put everything back:

```sh
sudo rm /etc/nut/jud-ups-dry-run && sudo systemctl restart nut-server nut-monitor   # hosting box
sudo rm /etc/nut/jud-ups-dry-run && sudo systemctl restart nut-monitor              # CI box
rm ~/agent-runtime/just-understanding-data/agent-scripts/state/ups-nut/dry-run      # Mac Studio (launchd restarts upsmon)
sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/ups-check.py --report          # must print ok
```

`ups-check` reports a leftover dry-run flag as a problem, so a forgotten flag emails.

## Real power test

Before: `ups-check.py --report` prints `ok`; `stack-check.py --report` is clean; the Hetzner
standby is healthy and serving both productions; no deploy or important CI run is in flight;
nothing unsaved is open on the Mac Studio.

1. Pull the UPS's mains plug (leave everything else connected). The UPS beeps;
   `upsc eaton@localhost ups.status` shows `OB DISCHRG`.
2. Optional short-cut test: plug back in within 5 minutes. Status returns to `OL`, nothing shuts
   down, the event log shows `online`.
3. Leave it unplugged. At 5 minutes the CI box and the Mac Studio go down, then the hosting box
   (about 1 to 3 minutes later). Production keeps answering through Hetzner.
4. About 40 seconds after the hosting box goes dark the UPS clicks its outlets off. Keep the
   plug out for a minute to see everything really is off, then plug it back in.
5. The outlets come back and all three machines start by themselves. If a MinisForum box stays
   off, its firmware AC-loss setting is wrong (see Requirements): press its power button and fix
   the setting.
6. After about 3 minutes check, on the hosting box:

```sh
sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/ups-check.py --report        # ok, three clients
sudo python3 /opt/jud-ci/agent-loops/a-series-hosting/stack-check/stack-check.py --report
systemctl status jud-ups-resume.service    # started the tunnels; record in /var/lib/jud-ups/stopped.last.json
journalctl -b -1 -t jud-ups-shutdown       # the ordered stop from the previous boot
docker ps --format '{{.Names}}\t{{.Status}}'
```

   and that the CI runners are online and the Mac Studio's launchd jobs are back
   (`scripts/install-launchd-tasks.sh --audit`).

Plugging back in during step 3 (after the forced shutdown started) does not abort it: the
shutdown completes and the UPS still power-cycles the outlets, which is what brings the machines
back.

## Files

| Path | Purpose |
|---|---|
| `settings.env` | Every address and timing |
| `primary/install-primary.sh` | Renders `/etc/nut/*` and installs the units on the hosting box |
| `primary/jud-ups-event` | `upssched` command: logs events, forces the shutdown when the timer fires |
| `primary/jud-ups-shutdown` | `upsmon` shutdown command: ordered stop, wait for secondaries, power off |
| `primary/stacks.py`, `jud-ups-resume.service` | Ordered container stop and the restart after boot |
| `primary/ups-check.py`, `jud-ups-check.*` | Health check |
| `primary/ups-notify.py`, `jud-ups-notify.*` | Power event emails |
| `primary/10-jud-wait-tailscale.conf` | `upsd` starts after Tailscale |
| `secondary-linux/` | CI box installer and shutdown command |
| `secondary-macos/` | Mac Studio installer (launchd agent `com.jud.ups-nut`), shutdown and event log scripts |

## Removing it

Hosting box: `sudo systemctl disable --now nut-monitor nut-server nut-driver@eaton jud-ups-check.timer jud-ups-notify.path jud-ups-resume.service`.
CI box: `sudo systemctl disable --now nut-monitor`. Mac Studio:
`launchctl bootout gui/$(id -u)/com.jud.ups-nut && rm ~/Library/LaunchAgents/com.jud.ups-nut.plist`.
With NUT stopped nothing shuts down on a power cut and the machines run until the battery is empty.

Tests: `python3 -m unittest tests.test_ups_nut`.
