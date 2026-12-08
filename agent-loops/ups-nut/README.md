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

Everything is set in `settings.env` (installed as `/etc/nut/jud-ups.env`). The policy: shed the
Mac Studio and the CI box early, keep the hosting box up as long as the battery safely allows.

1. Mains fails. The UPS goes on battery and an email is queued (best effort: the internet may be
   down too). Each secondary starts its own 120 second timer (`upssched`).
2. Power back within 120 seconds: the timers are cancelled and nothing else happens.
3. Still on battery after 120 seconds: the two secondaries shut themselves down.
   - CI box: `systemctl poweroff` (systemd stops the runners and Docker).
   - Mac Studio: `sudo -n /sbin/shutdown -h -u now` (clean halt; UPS mode keeps the power on for
     five more minutes in case the outlet cut comes straight away).
   The hosting box keeps running alone, which roughly doubles the remaining runtime.
4. **Mains returns before the battery is low.** The secondaries are off and only an outlet cycle
   switches them back on. Once mains has been stable for 300 seconds, and a secondary still does
   not answer, the hosting box restarts itself through that cycle (step 6): about five minutes
   of hosting downtime with production on the Hetzner standby. If mains fails again inside the
   300 seconds, the restart is cancelled and the hosting box carries on on battery.
5. **The battery reaches 20%.** `upsmon` on the hosting box forces the shutdown (step 6). This is
   its last safe moment: the sequence needs about three minutes.
6. Forced shutdown on the hosting box (`jud-ups-shutdown`):
   - any secondary that is still up is told to shut down (forced shutdown flag on `upsd`);
   - `stacks.py stop`: containers stop in order, each with its own signal and grace period:
     tunnels first (Cloudflare drops the origin at once and the Hetzner standby serves
     production), then APIs/MCP/workers, then Redis/proxies/model servers, then the staging
     Postgres containers, then the collector. Each project owns its plan in
     `/etc/jud/ups-shutdown.d/` (below);
   - waits up to 120 seconds until both secondaries stop answering, then `systemctl poweroff`;
   - at the very end of its shutdown it tells the UPS to cut the outlets after 40 seconds and
     restore them 60 seconds later, once mains is present (`nutshutdown`, shipped by the NUT
     package).
7. When the outlets come back every machine starts (see Requirements). On the hosting box Docker
   restarts the `always` containers and `jud-ups-resume.service` starts everything the shutdown
   stopped, including the `unless-stopped` tunnels that Docker would leave down.
   `jud-stack-check` then verifies the stacks as after any reboot.

If the hosting box is unreachable while the UPS is on battery, each secondary shuts itself down
after 25 seconds (`DEADTIME`). If the UPS never cuts the outlets (failed command), the hosting box
reboots 65 seconds after asking, rather than staying off.

## Requirements outside this repository

- **Firmware on both MinisForum boxes: restore on AC power loss = Power On** (not "Last State",
  not "Off"). Without it the CI box stays off after the outlets return. Check it at the first
  real test.
- Both secondaries are fully powered off when the outlets cycle: under the 120s early-shed policy
  the Mac Studio's 5-minute `-u` UPS-mode halt window always expires before the outlet cut (even if
  mains returns immediately, `MAINS_STABLE_RESTART_SECONDS` is 300s). Confirm at the first real
  test whether the Mac Studio auto-boots on AC return after a clean power-off (`pmset autorestart 1`);
  if it stays off, it needs a scheduled power-on (`sudo pmset repeat wakeorpoweron ...`) or to wait
  for the primary's forced shutdown instead of early-shedding.
- Which devices are actually on the UPS's battery outlets has not been verified from software: the
  first real test shows it (anything that stays up, or dies at once, is on the wrong outlet).
- Mac Studio: `pmset -g | grep autorestart` is 1, auto-login is on (launchd agents need the
  session), and `/etc/sudoers.d/reboot-nopasswd` allows `/sbin/shutdown` without a password. The
  installer refuses without the sudo rule.
- The three machines and the network switch (plus the Wi-Fi AP/router if any machine uses Wi-Fi
  instead of wired Ethernet) must be on the UPS's **battery** outlets. If the network path between
  them loses power at the cut, the secondaries never hear `ONBATT` or `FSD`.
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
- `jud-ups-notify.path`: emails power events (on battery, secondaries shut down, back on mains,
  restart, low battery, lost UPS communication after 2 minutes with a 30 minute cooldown, battery
  replacement) from `ups-monitor@provenagents.dev` to the host alert recipient. Repeated `nocomm`
  events are logged only so an unplugged USB cable does not spam mail or burn the 1Password quota.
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

Dry-run flags make the three shutdown commands log instead of act. The timers and the signalling
still run for real.

```sh
sudo touch /etc/nut/jud-ups-dry-run        # hosting box AND CI box
touch ~/agent-runtime/just-understanding-data/agent-scripts/state/ups-nut/dry-run   # Mac Studio
# fake the on-battery event exactly as upsmon raises it
sudo -u nut env NOTIFYTYPE=ONBATT UPSNAME=eaton@localhost /usr/sbin/upssched rehearsal              # hosting box
sudo -u nut env NOTIFYTYPE=ONBATT UPSNAME=eaton@100.89.165.104:3493 /usr/sbin/upssched rehearsal    # CI box
# 120 s later the CI box logs its dry shutdown; 140 s later the hosting box marks the secondaries
# as shut down. Then fake mains returning on the hosting box and wait 300 s:
sudo -u nut env NOTIFYTYPE=ONLINE UPSNAME=eaton@localhost /usr/sbin/upssched rehearsal
journalctl -f -t jud-ups-event -t jud-ups-shutdown ; cat /var/lib/jud-ups/events/log
```

In a dry run the secondaries still answer, so the restart is skipped ("every secondary answers").
`sudo -u nut upsmon -c fsd` on the hosting box rehearses the forced shutdown itself.

Afterwards the Linux `upsmon` processes that ran a dry shutdown have exited. Put everything back:

```sh
sudo rm -f /etc/nut/jud-ups-dry-run && sudo systemctl restart nut-server nut-monitor   # hosting box
sudo rm -f /etc/nut/jud-ups-dry-run && sudo systemctl restart nut-monitor              # CI box
rm ~/agent-runtime/just-understanding-data/agent-scripts/state/ups-nut/dry-run         # Mac Studio (launchd restarts upsmon)
sudo python3 /opt/jud-ci/agent-loops/ups-nut/primary/ups-check.py --report             # must print ok
```

`ups-check` reports a leftover dry-run flag as a problem, so a forgotten flag emails.

## Real power test

Before: `ups-check.py --report` prints `ok`; `stack-check.py --report` is clean; the Hetzner
standby is healthy and serving both productions; no deploy or important CI run is in flight;
nothing unsaved is open on the Mac Studio.

1. Pull the UPS's mains plug (leave everything else connected). The UPS beeps;
   `upsc eaton@localhost ups.status` shows `OB DISCHRG`.
2. Optional short-cut test: plug back in within 2 minutes. Status returns to `OL`, nothing shuts
   down.
3. Leave it unplugged. At 2 minutes the CI box and the Mac Studio shut down. The hosting box and
   both sites stay up; `ups.load` drops.
4. Plug back in (after the secondaries are off). The event log shows `online`, and 5 minutes
   later `mains-restart`: the hosting box stops its stacks and powers off (1 to 3 minutes;
   production keeps answering through Hetzner), then the UPS clicks its outlets off for a minute
   and back on.
5. All three machines start by themselves. If a MinisForum box stays off, its firmware AC-loss
   setting is wrong; if the Mac Studio stays off, see Requirements. Press the power button and
   fix the setting.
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

The low-battery path (step 5 of the sequence) is the same forced shutdown, triggered by the UPS
at 20% instead of by mains returning. Testing it for real means draining the battery for an hour
or more; the trigger itself is standard `upsmon` behaviour.

## Files

| Path | Purpose |
|---|---|
| `settings.env` | Every address and timing |
| `primary/install-primary.sh` | Renders `/etc/nut/*` and installs the units on the hosting box |
| `primary/jud-ups-event` | `upssched` command: logs events, restarts through the outlet cycle once mains is stable |
| `primary/jud-ups-shutdown` | `upsmon` shutdown command: ordered stop, wait for secondaries, power off |
| `primary/stacks.py`, `jud-ups-resume.service` | Ordered container stop and the restart after boot |
| `primary/ups-check.py`, `jud-ups-check.*` | Health check |
| `primary/ups-notify.py`, `jud-ups-notify.*` | Power event emails |
| `primary/10-jud-wait-tailscale.conf` | `upsd` starts after Tailscale |
| `secondary-linux/` | CI box installer, on-battery timer command and shutdown command |
| `secondary-macos/` | Mac Studio installer (launchd agent `com.jud.ups-nut`), shutdown, timer and event log scripts |

## Removing it

Hosting box: `sudo systemctl disable --now nut-monitor nut-server nut-driver@eaton jud-ups-check.timer jud-ups-notify.path jud-ups-resume.service`.
CI box: `sudo systemctl disable --now nut-monitor`. Mac Studio:
`launchctl bootout gui/$(id -u)/com.jud.ups-nut && rm ~/Library/LaunchAgents/com.jud.ups-nut.plist`.
With NUT stopped nothing shuts down on a power cut and the machines run until the battery is empty.

Tests: `python3 -m unittest tests.test_ups_nut`.
