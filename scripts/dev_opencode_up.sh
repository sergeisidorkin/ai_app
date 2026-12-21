#!/usr/bin/env bash
# Prepare the local personal OpenCode stand. Does not touch /opt/opencode,
# production networks, or the production linux-x64 image build on the server.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/deploy/opencode"
DATA="$SRC/data"
LITELLM_CONTAINER="${LITELLM_CONTAINER:-imcmontanai-litellm-1}"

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

append_env_if_missing() {
  local file="$1"
  local key="$2"
  local value="$3"
  [[ -f "$file" ]] || return 0
  if grep -q "^${key}=" "$file"; then
    return 0
  fi
  printf '\n%s=%s\n' "$key" "$value" >> "$file"
}

if [[ -z "${LITELLM_MASTER_KEY:-}" ]] && docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
  LITELLM_MASTER_KEY="$(docker exec "$LITELLM_CONTAINER" printenv LITELLM_MASTER_KEY || true)"
fi
if [[ -n "${LITELLM_MASTER_KEY:-}" ]]; then
  append_env_if_missing "$ROOT/.env" "LITELLM_MASTER_KEY" "$LITELLM_MASTER_KEY"
  append_env_if_missing "$ROOT/.env.dev" "LITELLM_MASTER_KEY" "$LITELLM_MASTER_KEY"
fi

if [[ -z "${MCP_GUARD_INTERNAL_TOKEN:-}" ]]; then
  MCP_GUARD_INTERNAL_TOKEN="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
)"
fi
append_env_if_missing "$ROOT/.env" "MCP_GUARD_INTERNAL_TOKEN" "$MCP_GUARD_INTERNAL_TOKEN"
append_env_if_missing "$ROOT/.env.dev" "MCP_GUARD_INTERNAL_TOKEN" "$MCP_GUARD_INTERNAL_TOKEN"

mkdir -p "$DATA/users" "$DATA/project-mounts-ro" "$DATA/skills"
cp "$SRC/AGENTS.md" "$DATA/AGENTS.md"
python3 - "$SRC/opencode.json.template" "$DATA/opencode.json.template" "${OPENCODE_LOCAL_MODEL:-local-main}" <<'PY'
import json, sys
from pathlib import Path
src, dest, model = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
payload = json.loads(src.read_text(encoding="utf-8"))
payload["model"] = f"corporate-gateway/{model}"
payload["mcp"]["servers"]["nextcloud"]["url"] = "http://nextcloud-mcp-guard:4050/mcp"
dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

if ! docker network inspect opencode-llm >/dev/null 2>&1; then
  docker network create --internal opencode-llm >/dev/null
fi
if ! docker network inspect opencode-publish >/dev/null 2>&1; then
  docker network create opencode-publish >/dev/null
fi

if docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
  if ! docker inspect -f '{{json .NetworkSettings.Networks}}' "$LITELLM_CONTAINER" | grep -q 'opencode-llm'; then
    docker network connect --alias litellm opencode-llm "$LITELLM_CONTAINER"
  fi
else
  echo "LiteLLM container $LITELLM_CONTAINER is not running." >&2
  exit 1
fi

ARCH="$(docker version --format '{{.Server.Arch}}')"
DOCKERFILE="$SRC/Dockerfile"
PLATFORM_ARGS=()
if [[ "$ARCH" == "arm64" || "$ARCH" == "aarch64" ]]; then
  DOCKERFILE="$SRC/Dockerfile.local"
fi

if ! docker image inspect imc-opencode:2.6.4 >/dev/null 2>&1; then
  echo "Building local imc-opencode:2.6.4"
  docker build -t imc-opencode:2.6.4 -f "$DOCKERFILE" "$SRC"
fi

if ! curl -fsS --max-time 2 http://127.0.0.1:8010/ >/dev/null 2>&1; then
  nohup python3 "$SRC/local_console_proxy.py" >/tmp/ai-console-local-proxy.log 2>&1 &
  echo $! >/tmp/ai-console-local-proxy.pid
fi

cat <<'EOF'

Local OpenCode stand is ready.
Django app:          http://127.0.0.1:8000
Console proxy:       http://127.0.0.1:8010
Start Django with:   ./scripts/dev_up.sh
Then open:           http://127.0.0.1:8000/ai-console/
OnlyOffice panel:    open a project docx from local Nextcloud
EOF
