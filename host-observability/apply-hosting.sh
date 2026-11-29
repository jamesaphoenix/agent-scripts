#!/usr/bin/env bash
# Deploys the single shared collector (four product routes) on the A Series hosting box.
# Handles the first install as well as later releases. Run as root from a directory holding
# the rendered files:
#   build.py --profile hosting > config.json
#   build.py --profile hosting --compose --docker-gid "$(getent group docker | cut -d: -f3)" > compose.json
#   apply-hosting.sh --dry-run | --apply [credentials.json]
# credentials.json (Google application default credentials for the collector's service
# account) is required on the first install only; later releases reuse the installed copy.
# Validates the config with the pinned image before replacing anything and rolls back to
# the previous release if the new collector is not healthy. current.json keeps target
# minisforum-staging because the app repos' receivers refuse any other value.
set -euo pipefail
STATE=/srv/jud/observability; SRC="$PWD"; CRED="$STATE/credentials/application-default-credentials.json"
mode="${1:---dry-run}"; NEW_CRED="${2:-}"
IMG="$(python3 -c "import json;print(json.load(open('$SRC/compose.json'))['services']['host-collector']['image'])")"
PREV=""; [[ -e "$STATE/current.json" ]] && PREV="$(python3 -c "import json;print(json.load(open('$STATE/current.json'))['release'])")"
TS_IP="$(tailscale ip -4 | head -1)"
grep -q "\"$TS_IP:32018:4318\"" "$SRC/compose.json" || { echo "compose.json does not bind this host's Tailscale address $TS_IP: wrong profile" >&2; exit 1; }
GID="$(getent group docker | cut -d: -f3)"
python3 -c "import json,sys;sys.exit(0 if json.load(open('$SRC/compose.json'))['services']['host-collector']['group_add']==['$GID'] else 1)" \
  || { echo "compose.json group_add is not this host's docker gid $GID: render with --docker-gid $GID" >&2; exit 1; }
[[ -e "$CRED" || -n "$NEW_CRED" ]] || { echo "first install: pass the credentials file as the second argument" >&2; exit 1; }
if [[ "$mode" == --dry-run ]]; then
  echo "would: write a new release under $STATE/releases/ and validate its config with $IMG"
  [[ -n "$NEW_CRED" ]] && echo "would: install $NEW_CRED as $CRED (10001:10001, 0600)"
  echo "would: docker compose -p jud-observability up -d host-collector (container jud-host-otel; previous release: ${PREV:-none})"
  echo "would: record the four projects in $STATE/current.json"
  exit 0
fi
[[ "$mode" == --apply ]] || { echo "unknown mode" >&2; exit 2; }
mkdir -p "$STATE/queue-shared" "$STATE/credentials" "$STATE/releases"
if [[ -n "$NEW_CRED" && ! "$NEW_CRED" -ef "$CRED" ]]; then install -m 600 "$NEW_CRED" "$CRED"; fi
chmod 700 "$STATE/queue-shared" "$STATE/credentials"; chmod 600 "$CRED"
chown -R 10001:10001 "$STATE/queue-shared" "$STATE/credentials"
REL="$STATE/releases/$(python3 -c 'import uuid;print(uuid.uuid4().hex)')"
install -d -m 700 "$REL"; install -m 644 "$SRC/config.json" "$REL/config.json"; install -m 600 "$SRC/compose.json" "$REL/compose.json"
docker run --rm --user 10001:10001 -v "$REL/config.json:/etc/otel-collector/config.json:ro" -v "$STATE/credentials:/var/secrets/google:ro" \
  -v /proc:/hostfs/proc:ro -v /sys:/hostfs/sys:ro -v "$STATE/queue-shared:/var/lib/shared-queue" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/var/secrets/google/application-default-credentials.json "$IMG" validate --config=/etc/otel-collector/config.json
echo "config valid"
[[ -e "$STATE/current.json" ]] && cp -p "$STATE/current.json" "$STATE/current.json.before-$(basename "$REL")"
docker compose -p jud-observability -f "$REL/compose.json" up -d --no-deps host-collector
ok=0; for _ in $(seq 1 30); do curl -fsS -o /dev/null http://127.0.0.1:32133/health/status && { ok=1; break; }; sleep 2; done
if [[ $ok != 1 ]]; then
  echo "new collector unhealthy" >&2; docker logs --tail 30 jud-host-otel >&2 || true
  if [[ -n "$PREV" ]]; then echo "rolling back to $PREV" >&2; docker compose -p jud-observability -f "$PREV/compose.json" up -d --no-deps host-collector
  else docker compose -p jud-observability -f "$REL/compose.json" down; fi
  exit 1
fi
python3 - "$STATE/current.json" "$REL" "$IMG" "$TS_IP" <<'PY'
import json,sys,time,os
path,rel,img,ip=sys.argv[1:]
d=json.load(open(path)) if os.path.exists(path) else {'target':'minisforum-staging','projects':{}}
if d.get('release'): d['previous_release']=d['release']
d.update({'release':rel,'image':img,'deployedAt':time.time(),'memoryLimit':'768m','native_otlp':'http://%s:32018'%ip})
d['projects'].update({'octospark-staging':'octospark-staging','trace-learn-staging':'tracelearn-staging',
                      'octospark-prod':'octospark-prod','trace-learn-prod':'tracelearn-prod'})
d['source']={'repository':'jamesaphoenix/agent-scripts','path':'host-observability','profile':'hosting'}
tmp=path+'.pending'; json.dump(d,open(tmp,'w'),indent=2); os.chmod(tmp,0o644); os.replace(tmp,path)
PY
echo "deployed $REL (previous ${PREV:-none})"
