#!/usr/bin/env bash
# Configure local Nextcloud SSO against Django on this machine.
# Production Nextcloud, compose, and env files stay unchanged.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_ENV="$ROOT/.env.dev"
CLIENT_ENV="$ROOT/deploy/nextcloud/local-oidc-client.env"
VENV_PYTHON="$ROOT/.venv/bin/python"
NC_CONTAINER="$(docker ps --format '{{.Names}}' | awk '/^nextcloud-nextcloud-/{print; exit}')"

if [[ ! -x "$VENV_PYTHON" ]]; then
  echo "Missing $VENV_PYTHON" >&2
  exit 1
fi
if [[ -z "$NC_CONTAINER" ]]; then
  echo "Local Nextcloud is not running. Start it with ./scripts/dev_nextcloud_up.sh first." >&2
  exit 1
fi
if [[ ! -f "$APP_ENV" ]]; then
  echo ".env.dev is missing." >&2
  exit 1
fi

load_env_file() {
  local file="$1"
  [[ -f "$file" ]] || return 0
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}

load_env_file "$ROOT/.env"
load_env_file "$APP_ENV"

upsert_env() {
  python3 - "$APP_ENV" "$@" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
updates = dict(item.split("=", 1) for item in sys.argv[2:])
text = path.read_text()
lines = text.splitlines()
seen = set()
out = []
for line in lines:
    key = line.split("=", 1)[0] if "=" in line and not line.startswith("#") else None
    if key in updates:
        out.append(f"{key}={updates[key]}")
        seen.add(key)
    else:
        out.append(line)
for key, value in updates.items():
    if key not in seen:
        out.append(f"{key}={value}")
Path(path).write_text("\n".join(out) + ("\n" if text.endswith("\n") or not text else "\n"))
PY
}

echo "Preparing local Django OIDC client"
SETUP_JSON="$(
  ENV_FILE="$APP_ENV" DJANGO_ENV=local "$VENV_PYTHON" "$ROOT/manage.py" setup_local_nextcloud_sso
)"
CLIENT_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["client_id"])' "$SETUP_JSON")"
DISCOVERY_URL="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["discovery_url"])' "$SETUP_JSON")"
ISSUER="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["issuer"])' "$SETUP_JSON")"

upsert_env \
  "NEXTCLOUD_SSO_ENABLED=True" \
  "NEXTCLOUD_OIDC_LOGIN_PATH=/apps/user_oidc/login/1" \
  "NEXTCLOUD_OIDC_PROVIDER_ID=1" \
  "NEXTCLOUD_OIDC_CLIENT_ID=${CLIENT_ID}" \
  "OIDC_ISSUER_URL=${ISSUER}" \
  "OIDC_RSA_PRIVATE_KEY_FILE=${ROOT}/deploy/nextcloud/local-oidc.key"

docker exec "$NC_CONTAINER" php occ app:install user_oidc >/dev/null 2>&1 || docker exec "$NC_CONTAINER" php occ app:enable user_oidc >/dev/null
# Local Nextcloud is HTTP on 127.0.0.1. Production stays on HTTPS and does
# not set this flag.
docker exec -u www-data "$NC_CONTAINER" php occ config:app:set user_oidc allow_insecure_http --value=true --type=boolean --lazy >/dev/null
docker exec -u www-data "$NC_CONTAINER" php occ group:add staff >/dev/null 2>&1 || true
# Local Cloud clicks first clear the previous Nextcloud session, then start
# Django SSO as the user who is currently logged into the app.
docker exec -u www-data "$NC_CONTAINER" php occ app:enable local_cloud_sso >/dev/null

if ! curl -fsS --max-time 5 -H "Host: host.docker.internal:8000" \
  "http://127.0.0.1:8000/o/.well-known/openid-configuration" >/dev/null; then
  echo "Django OIDC discovery is not ready. Restart ./scripts/dev_up.sh, then run this script again." >&2
  exit 1
fi

# Nextcloud must fetch discovery from the container, not from the Mac loopback.
if ! docker exec "$NC_CONTAINER" curl -fsS --max-time 5 "$DISCOVERY_URL" >/dev/null; then
  echo "Local Nextcloud cannot reach Django discovery at $DISCOVERY_URL" >&2
  exit 1
fi

CLIENT_SECRET="$(
  python3 - "$CLIENT_ENV" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("NEXTCLOUD_OIDC_CLIENT_SECRET="):
        print(line.split("=", 1)[1])
        break
PY
)"
if [[ -z "$CLIENT_SECRET" ]]; then
  echo "Local OIDC client secret was not written." >&2
  exit 1
fi

docker exec -e NC_OIDC_SECRET="$CLIENT_SECRET" -u www-data "$NC_CONTAINER" \
  php occ user_oidc:provider django \
  --clientid="$CLIENT_ID" \
  --clientsecret-env=NC_OIDC_SECRET \
  --discoveryuri="$DISCOVERY_URL" \
  --scope="openid email profile" \
  --unique-uid=0 \
  --use-private-key-jwt=0 \
  --mapping-uid=nextcloud_uid \
  --mapping-display-name=name \
  --mapping-email=email \
  --output=json >/dev/null

PROVIDER_ID="$(
  docker exec -u www-data "$NC_CONTAINER" php occ user_oidc:provider django --output=json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'
)"
upsert_env \
  "NEXTCLOUD_OIDC_LOGIN_PATH=/apps/user_oidc/login/${PROVIDER_ID}" \
  "NEXTCLOUD_OIDC_PROVIDER_ID=${PROVIDER_ID}"
docker exec -u www-data "$NC_CONTAINER" php occ config:app:set local_cloud_sso oidc_provider_id \
  --value="${PROVIDER_ID}" --type=integer --lazy >/dev/null

echo "Provisioning local staff users into Nextcloud"
ENV_FILE="$APP_ENV" DJANGO_ENV=local "$VENV_PYTHON" "$ROOT/manage.py" setup_local_nextcloud_sso --sync-users >/dev/null

echo
echo "Local Nextcloud SSO is configured."
echo "Open the Django app at http://127.0.0.1:8000, then click Облако."
echo "Restart ./scripts/dev_up.sh if the Cloud link still opens the Nextcloud password form."
