#!/usr/bin/env bash
# OpenSSH server for release deploys from the CI box. Tailscale SSH owns port 22 on the
# tailnet address, so this sshd listens on the Tailscale IP at port 2222 and admits only
# jud-deploy, by key, from the CI box. Idempotent. Run as root.
#   setup-deploy-sshd.sh --dry-run | --apply
set -euo pipefail
PORT=2222
CI_BOX="${JUD_CI_BOX_IP:-100.124.34.45}"
TS_IP="$(tailscale ip -4 | head -1)"
[[ "$TS_IP" =~ ^100\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "no Tailscale IPv4 address" >&2; exit 1; }
CONF=/etc/ssh/sshd_config.d/10-jud-deploy.conf
WANT="# Managed by agent-scripts (a-series-hosting/deploy-user/setup-deploy-sshd.sh).
Port $PORT
ListenAddress $TS_IP
AllowUsers jud-deploy@$CI_BOX
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitRootLogin no
X11Forwarding no
AllowAgentForwarding no
AllowTcpForwarding no"
# The Tailscale address does not exist until tailscaled is up; FreeBind lets the socket bind early.
FREEBIND='[Socket]
FreeBind=yes'
if [[ "${1:---dry-run}" != --apply ]]; then
  echo "would write $CONF:"; printf '%s\n' "$WANT" | sed 's/^/    /'
  echo "would write /etc/systemd/system/ssh.socket.d/10-jud-freebind.conf (FreeBind=yes)"
  echo "would run: apt-get install -y --no-install-recommends openssh-server"
  echo "would verify: sshd listens on $TS_IP:$PORT only, otherwise stop ssh and fail"
  exit 0
fi
install -d -m 755 /etc/ssh/sshd_config.d /etc/systemd/system/ssh.socket.d
printf '%s\n' "$WANT" > "$CONF"; chmod 644 "$CONF"
printf '%s\n' "$FREEBIND" > /etc/systemd/system/ssh.socket.d/10-jud-freebind.conf
dpkg -s openssh-server >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends openssh-server
sshd -t
systemctl daemon-reload
systemctl enable ssh.socket 2>/dev/null || systemctl enable ssh
systemctl restart ssh.socket 2>/dev/null || true
systemctl restart ssh 2>/dev/null || systemctl restart ssh.service
sleep 2
LISTEN="$(ss -ltnH "sport = :$PORT" | awk '{print $4}' | sort -u | tr '\n' ' ')"
OTHER="$(ss -ltnH 'sport = :22' | awk '{print $4}' | sort -u | tr '\n' ' ')"
echo "listening: $LISTEN"
for addr in $LISTEN; do
  [[ "$addr" == "$TS_IP:$PORT" ]] || { echo "sshd is listening on $addr: stopping it" >&2; systemctl stop ssh.socket ssh 2>/dev/null || true; exit 1; }
done
[[ -n "$LISTEN" && -z "$OTHER" ]] || { echo "unexpected sshd listeners: '$LISTEN' '$OTHER'" >&2; systemctl stop ssh.socket ssh 2>/dev/null || true; exit 1; }
sshd -T 2>/dev/null | grep -E "^(port|allowusers|passwordauthentication|permitrootlogin|listenaddress) " | tr '\n' ';'; echo
echo "known_hosts lines for runner-hooks/a-series-deploy-known-hosts:"
HK="$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"
printf '[%s]:%s %s\n' jamesaphoenix-ai-series-hosting "$PORT" "$HK" "$TS_IP" "$PORT" "$HK"
