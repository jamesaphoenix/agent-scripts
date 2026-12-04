#!/usr/bin/env bash
# Creates the release deploy user (docker group, key-only, no sudo), the per-project state
# directories and the shared host deploy lock. Idempotent. Run as root:
#   setup-jud-deploy.sh <public-key-file> [project ...]
# The public key is op://api-keys/A Series CI deploy SSH/public_key.
set -euo pipefail
PUBKEY_FILE="${1:?public key file required}"; shift
PROJECTS=("$@")
[[ ${#PROJECTS[@]} -gt 0 ]] || PROJECTS=(octospark-staging octospark-prod trace-learn-staging trace-learn-prod)
grep -Eq '^ssh-ed25519 [A-Za-z0-9+/=]+' "$PUBKEY_FILE" || { echo "not an ed25519 public key: $PUBKEY_FILE" >&2; exit 1; }
id jud-deploy >/dev/null 2>&1 || useradd -m -s /bin/bash -G docker jud-deploy
usermod -aG docker jud-deploy
passwd -l jud-deploy >/dev/null
install -d -o jud-deploy -g jud-deploy -m 700 /home/jud-deploy/.ssh
printf 'restrict %s\n' "$(head -1 "$PUBKEY_FILE")" > /home/jud-deploy/.ssh/authorized_keys
chown jud-deploy:jud-deploy /home/jud-deploy/.ssh/authorized_keys; chmod 600 /home/jud-deploy/.ssh/authorized_keys
install -d -m 755 /srv/jud
for project in "${PROJECTS[@]}"; do install -d -o jud-deploy -g jud-deploy -m 700 "/srv/jud/$project"; done
[ -e /srv/jud/deploy.host.lock ] || : > /srv/jud/deploy.host.lock
chown root:docker /srv/jud/deploy.host.lock; chmod 660 /srv/jud/deploy.host.lock
id jud-deploy; ls -la /srv/jud; sudo -l -U jud-deploy | tail -1
