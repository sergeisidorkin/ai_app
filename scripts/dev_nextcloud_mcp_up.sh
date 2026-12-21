#!/usr/bin/env bash
# Start the local Nextcloud MCP stack. Does not write /opt/nextcloud-mcp
# and does not change the production compose file.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$ROOT/deploy/nextcloud-mcp"
DATA="$DIR/local-data"
ENV_FILE="$DIR/nextcloud-mcp.env"

load_env_file() {
  local file="$1"
  [[ -f "$file" ]] || return 0
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}

load_env_file "$ROOT/.env"
load_env_file "$ROOT/.env.dev"

if [[ -z "${MCP_GUARD_INTERNAL_TOKEN:-}" ]]; then
  echo "MCP_GUARD_INTERNAL_TOKEN is missing. Run ./scripts/dev_opencode_up.sh first." >&2
  exit 1
fi

if ! docker network inspect opencode-llm >/dev/null 2>&1; then
  echo "opencode-llm is missing. Run ./scripts/dev_opencode_up.sh first." >&2
  exit 1
fi

mkdir -p "$DATA/data" "$DATA/empty-django-sock"

NC_CONTAINER="$(docker ps --format '{{.Names}}' | awk '/^nextcloud-nextcloud-/{print; exit}')"
if [[ -z "$NC_CONTAINER" ]]; then
  echo "Local Nextcloud is not running. Start it with ./scripts/dev_nextcloud_up.sh first." >&2
  exit 1
fi
docker exec "$NC_CONTAINER" php occ app:install oidc >/dev/null 2>&1 || docker exec "$NC_CONTAINER" php occ app:enable oidc >/dev/null
docker exec "$NC_CONTAINER" php occ app:install user_oidc >/dev/null 2>&1 || docker exec "$NC_CONTAINER" php occ app:enable user_oidc >/dev/null

if [[ ! -f "$ENV_FILE" ]]; then
  TOKEN_ENCRYPTION_KEY="$(python3 - <<'PY'
from cryptography.fernet import Fernet
print(Fernet.generate_key().decode())
PY
)"
  cat > "$ENV_FILE" <<EOF
ROOT=$DATA
NEXTCLOUD_MCP_IMAGE=ghcr.io/cbcoutinho/nextcloud-mcp-server:0.272.4
NEXTCLOUD_MCP_PORT=4051
NEXTCLOUD_MCP_GUARD_PORT=4050
MCP_DEPLOYMENT_MODE=login_flow
NEXTCLOUD_HOST=http://host.docker.internal:8091
NEXTCLOUD_PUBLIC_ISSUER_URL=http://127.0.0.1:8091
NEXTCLOUD_PUBLIC_URL=http://127.0.0.1:8091
NEXTCLOUD_MCP_SERVER_URL=http://127.0.0.1:4051
NEXTCLOUD_OIDC_CLIENT_ID=${NEXTCLOUD_OIDC_CLIENT_ID:-}
NEXTCLOUD_OIDC_CLIENT_SECRET=${NEXTCLOUD_OIDC_CLIENT_SECRET:-}
CIMD_ALLOWED_HOSTS=opencode.ai
TOKEN_ENCRYPTION_KEY=$TOKEN_ENCRYPTION_KEY
TOKEN_STORAGE_DB=/app/data/tokens.db
MCP_GUARD_INTERNAL_TOKEN=$MCP_GUARD_INTERNAL_TOKEN
ENABLE_SEMANTIC_SEARCH=false
MCP_DISABLED_TOOLS=nc_webdav_delete_resource,nc_webdav_restore_from_trash
AI_APP_SOCK_GID=$(id -g)
EOF
  chmod 600 "$ENV_FILE"
fi

if ! grep -q '^NEXTCLOUD_OIDC_CLIENT_SECRET=.\+' "$ENV_FILE"; then
  CLIENT_JSON="$(docker exec "$NC_CONTAINER" php occ oidc:list)"
  python3 - "$ENV_FILE" "$CLIENT_JSON" "$NC_CONTAINER" <<'PY'
import json, re, subprocess, sys
from pathlib import Path
env_path = Path(sys.argv[1])
clients = json.loads(sys.argv[2])
container = sys.argv[3]
payload = next((item for item in clients if item.get("name") == "nextcloud-mcp"), None)
if payload is None:
    created = subprocess.check_output(
        [
            "docker", "exec", container, "php", "occ", "oidc:create", "nextcloud-mcp",
            "http://127.0.0.1:4051/oauth/callback", "http://127.0.0.1:4051/callback",
            "--allowed_scopes=openid profile email files.read files.write",
        ],
        text=True,
    )
    payload = json.loads(created)
text = env_path.read_text()
text = re.sub(r"^NEXTCLOUD_OIDC_CLIENT_ID=.*$", f"NEXTCLOUD_OIDC_CLIENT_ID={payload['client_id']}", text, flags=re.M)
text = re.sub(r"^NEXTCLOUD_OIDC_CLIENT_SECRET=.*$", f"NEXTCLOUD_OIDC_CLIENT_SECRET={payload['client_secret']}", text, flags=re.M)
env_path.write_text(text)
PY
fi

docker compose \
  --project-directory "$DIR" \
  --env-file "$ENV_FILE" \
  -f "$DIR/docker-compose.yml" \
  -f "$DIR/docker-compose.local.yml" \
  up -d --build

echo
echo "Local Nextcloud MCP:   http://127.0.0.1:4051"
echo "Local MCP guard:       http://127.0.0.1:4050"
echo "Django must listen on 0.0.0.0:8000 so the guard can reach it."
