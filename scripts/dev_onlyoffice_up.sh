#!/usr/bin/env bash
# Start local OnlyOffice on http://127.0.0.1:8092 and connect local Nextcloud to it.
# Does not touch the production container onlyoffice-documentserver-1.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$ROOT/deploy/onlyoffice"
ENV_FILE="$DIR/onlyoffice.local.env"
APP_ENV="$ROOT/.env.dev"
COMPOSE=(docker compose -f "$DIR/docker-compose.local.yml" --project-directory "$DIR")
CONTAINER=onlyoffice-documentserver-local
NEXTCLOUD_CONTAINER=nextcloud-nextcloud-1
AI_GUID='asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}'
OLD_AI_GUID='asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}'
OLDER_AI_GUID='asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}'
OLDEST_AI_GUID='asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}'
LEGACY_AI_GUID='asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}'
ANCIENT_AI_GUID='asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}'
STYLES_GUID='asc.{B0DC41D8-05AC-45D3-8125-05592447BE15}'

if ! docker network inspect nextcloud_default >/dev/null 2>&1; then
  echo "Local Nextcloud is not up. Run ./scripts/dev_nextcloud_up.sh first." >&2
  exit 1
fi

python3 - "$APP_ENV" "$ENV_FILE" <<'PY'
import sys
from pathlib import Path

app_env, dest = Path(sys.argv[1]), Path(sys.argv[2])
secret = ""
if app_env.is_file():
    for line in app_env.read_text().splitlines():
        if line.startswith("ONLYOFFICE_JWT_SECRET="):
            secret = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
enabled = "true" if secret else "false"
dest.write_text(f"JWT_ENABLED={enabled}\nJWT_SECRET={secret}\n")
print(f"JWT_ENABLED={enabled}")
PY

if docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$CONTAINER" 2>/dev/null || true)"
  if [[ "$project" != "onlyoffice-local" ]]; then
    echo "Replacing the previous local Document Server on 127.0.0.1:8092"
    docker rm -f "$CONTAINER" >/dev/null
  fi
fi

echo "Starting local OnlyOffice"
"${COMPOSE[@]}" up -d

echo "Waiting until Document Server answers"
ready=0
for _ in $(seq 1 36); do
  if curl -fsS --max-time 3 http://127.0.0.1:8092/healthcheck >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 5
done
if [[ "$ready" -ne 1 ]]; then
  echo "Document Server did not become ready on http://127.0.0.1:8092" >&2
  exit 1
fi

install_plugin() {
  local folder="$1"
  local src="$2"
  local remote="/var/www/onlyoffice/documentserver/sdkjs-plugins/${folder}"
  docker exec "$CONTAINER" mkdir -p "$remote"
  docker cp "$src/." "$CONTAINER:$remote/"
  docker exec "$CONTAINER" bash -lc "cd '$remote' && \
    gzip -c -n config.json > config.json.gz && \
    gzip -c -n index.html > index.html.gz && \
    mkdir -p scripts && \
    for js in scripts/*.js; do gzip -c -n \"\$js\" > \"\$js.gz\"; done && \
    chmod -R a+rX ."
  curl --globoff --fail --silent --show-error "http://127.0.0.1:8092/sdkjs-plugins/${folder}/config.json" >/dev/null
}

# The editor caches plugin files for a year. A new folder name is a new URL,
# so the panel picks up the script without a stale copy of the old button.
AI_STAMP="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest()[:8])' "$ROOT/onlyoffice/ai-panel/scripts/panel.js")"
AI_FOLDER="${AI_GUID}-${AI_STAMP}"
docker exec "$CONTAINER" find /var/www/onlyoffice/documentserver/sdkjs-plugins -mindepth 1 -maxdepth 1 -type d \( -name "${AI_GUID}*" -o -name "${OLD_AI_GUID}*" -o -name "${OLDER_AI_GUID}*" -o -name "${OLDEST_AI_GUID}*" -o -name "${LEGACY_AI_GUID}*" -o -name "${ANCIENT_AI_GUID}*" \) -exec rm -rf {} +
install_plugin "$AI_FOLDER" "$ROOT/onlyoffice/ai-panel"
install_plugin "$STYLES_GUID" "$ROOT/onlyoffice/styles-panel"
echo "Plugins are served"

# Load the panel plugin with every document so its icon is on the left rail.
# The editor patch below leaves that panel closed until the icon is clicked.
ai_autostart="$(docker exec -i "$CONTAINER" python3 - "$AI_GUID" <<'PY'
import json
import sys
from pathlib import Path

guid = sys.argv[1]
path = Path("/etc/onlyoffice/documentserver/local.json")
data = json.loads(path.read_text())
plugins = data.setdefault("services", {}).setdefault("CoAuthoring", {}).setdefault("plugins", {})
current = list(plugins.get("autostart") or [])
if guid in current:
    print("present")
    raise SystemExit(0)
current.append(guid)
plugins["autostart"] = current
plugins.setdefault("uri", "/sdkjs-plugins")
path.write_text(json.dumps(data, indent=2) + "\n")
print("added")
PY
)"
echo "IMC AI autostart: ${ai_autostart}"
if [[ "$ai_autostart" == "added" ]]; then
  docker exec "$CONTAINER" supervisorctl restart ds:docservice
fi

# Autostart inserts the left icon. Skip the editor's automatic panel open so
# the icon does not flash open and closed while the document loads.
panel_state="$(docker exec -i "$CONTAINER" python3 - < "$ROOT/deploy/onlyoffice/keep_panel_closed.py")"
echo "IMC AI panel stays closed: ${panel_state}"
if [[ "$panel_state" == "reload" ]]; then
  docker exec "$CONTAINER" nginx -s reload
fi

if ! docker ps --format '{{.Names}}' | grep -qx "$NEXTCLOUD_CONTAINER"; then
  echo "Nextcloud container is not running, so the connector was not configured."
  echo "Document Server: http://127.0.0.1:8092"
  exit 0
fi

if docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ app:list --no-warnings | grep -q 'onlyoffice:'; then
  docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ app:enable onlyoffice --no-warnings
else
  docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ app:install onlyoffice --no-warnings
fi

docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:system:set allow_local_remote_servers --type=bool --value=true --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:system:set trusted_domains 2 --value="$NEXTCLOUD_CONTAINER" --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:app:set onlyoffice DocumentServerUrl --value="http://127.0.0.1:8092/" --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:app:set onlyoffice DocumentServerInternalUrl --value="http://${CONTAINER}/" --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:app:set onlyoffice StorageUrl --value="http://${NEXTCLOUD_CONTAINER}/" --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:app:set onlyoffice jwt_header --value="AuthorizationJwt" --no-warnings >/dev/null
docker exec -u www-data "$NEXTCLOUD_CONTAINER" php occ config:app:set onlyoffice verify_peer_off --value="true" --no-warnings >/dev/null

ONLYOFFICE_JWT_SECRET="$(
  python3 - "$ENV_FILE" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("JWT_SECRET="):
        sys.stdout.write(line.split("=", 1)[1])
        break
PY
)"
export ONLYOFFICE_JWT_SECRET
if [[ -n "$ONLYOFFICE_JWT_SECRET" ]]; then
  docker exec -e ONLYOFFICE_JWT_SECRET -u www-data "$NEXTCLOUD_CONTAINER" \
    php occ config:app:set onlyoffice jwt_secret --value="$ONLYOFFICE_JWT_SECRET" --no-warnings >/dev/null
else
  docker exec -u www-data "$NEXTCLOUD_CONTAINER" \
    php occ config:app:delete onlyoffice jwt_secret --no-warnings >/dev/null || true
fi
unset ONLYOFFICE_JWT_SECRET

echo "Checking that Nextcloud can reach Document Server"
docker exec "$NEXTCLOUD_CONTAINER" curl -fsS --max-time 8 "http://${CONTAINER}/healthcheck" >/dev/null

cat <<EOF

Local OnlyOffice: http://127.0.0.1:8092
Local Nextcloud:  http://127.0.0.1:8091
The Nextcloud connector uses this Document Server.
Open a docx from the local Nextcloud. The project panel calls http://127.0.0.1:8000.
EOF
