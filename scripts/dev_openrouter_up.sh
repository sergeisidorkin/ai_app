#!/usr/bin/env bash
# Publish OpenRouter models onto the local OpenCode stand through llm-relay-dev.
# Production /opt/litellm and https://llm-relay.imcmontanai.ru stay untouched.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$ROOT/deploy/opencode/data"
CATALOG="$ROOT/deploy/opencode/local_openrouter_catalog.py"
CONTAINER="${LOCAL_LITELLM_CONTAINER:-ai-app-litellm-local}"
IMC_LITELLM="${LITELLM_CONTAINER:-imcmontanai-litellm-1}"
IMAGE="${LOCAL_LITELLM_IMAGE:-ghcr.io/berriai/litellm:main-stable}"
HOST_PORT="${LOCAL_LITELLM_PORT:-4010}"
ENV_FILE="$DATA/litellm-openrouter.env"
CONFIG_FILE="$DATA/litellm-openrouter.yaml"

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

mkdir -p "$DATA"

if [[ -z "${OPENROUTER_API_BASE:-}" ]]; then
  OPENROUTER_API_BASE="https://llm-relay-dev.imcmontanai.ru/api/v1"
fi
if [[ "$OPENROUTER_API_BASE" != "https://llm-relay-dev.imcmontanai.ru/api/v1" ]]; then
  echo "Local stand OpenRouter must use https://llm-relay-dev.imcmontanai.ru/api/v1" >&2
  exit 1
fi

set +e
python3 "$CATALOG" ${OPENCODE_LOCAL_MODEL:+--default "$OPENCODE_LOCAL_MODEL"}
catalog_status=$?
set -e
if [[ "$catalog_status" -eq 3 ]]; then
  exit 3
fi
if [[ "$catalog_status" -ne 0 ]]; then
  exit "$catalog_status"
fi

if [[ -z "${LITELLM_MASTER_KEY:-}" ]]; then
  echo "LITELLM_MASTER_KEY is missing" >&2
  exit 1
fi
if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "Local OpenRouter catalog was not written" >&2
  exit 1
fi

umask 077
cat > "$ENV_FILE" <<EOF
LITELLM_MASTER_KEY=${LITELLM_MASTER_KEY}
OPENROUTER_API_KEY=${OPENROUTER_API_KEY}
OPENROUTER_API_BASE=${OPENROUTER_API_BASE}
EOF
chmod 600 "$ENV_FILE"

if docker inspect "$CONTAINER" >/dev/null 2>&1; then
  docker rm -f "$CONTAINER" >/dev/null
fi

docker run -d \
  --name "$CONTAINER" \
  --restart unless-stopped \
  -p "127.0.0.1:${HOST_PORT}:4000" \
  -v "$CONFIG_FILE:/app/config.yaml:ro" \
  --env-file "$ENV_FILE" \
  "$IMAGE" \
  --config /app/config.yaml --port 4000 >/dev/null

ready=0
for _ in $(seq 1 40); do
  if curl -fsS --max-time 2 -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
    "http://127.0.0.1:${HOST_PORT}/v1/models" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" -ne 1 ]]; then
  echo "Local OpenRouter LiteLLM did not become ready on 127.0.0.1:${HOST_PORT}" >&2
  docker logs --tail 40 "$CONTAINER" >&2 || true
  exit 1
fi

if ! docker network inspect opencode-llm >/dev/null 2>&1; then
  docker network create --internal opencode-llm >/dev/null
fi
if docker inspect "$IMC_LITELLM" >/dev/null 2>&1; then
  if docker inspect -f '{{json .NetworkSettings.Networks}}' "$IMC_LITELLM" | grep -q 'opencode-llm'; then
    docker network disconnect opencode-llm "$IMC_LITELLM" >/dev/null
  fi
fi
if ! docker inspect -f '{{json .NetworkSettings.Networks}}' "$CONTAINER" | grep -q 'opencode-llm'; then
  docker network connect --alias litellm opencode-llm "$CONTAINER"
fi

set_env_value() {
  local file="$1"
  local key="$2"
  local value="$3"
  [[ -f "$file" ]] || return 0
  SET_ENV_VALUE="$value" python3 - "$file" "$key" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
key = sys.argv[2]
value = os.environ.get("SET_ENV_VALUE", "")
text = path.read_text(encoding="utf-8")
lines = text.splitlines(keepends=True)
found = False
out = []
for line in lines:
    raw = line.rstrip("\r\n")
    ending = line[len(raw):] or "\n"
    if raw.startswith(f"{key}="):
        found = True
        out.append(f"{key}={value}{ending}")
    else:
        out.append(line)
if not found:
    if text and not text.endswith(("\n", "\r\n")):
        out.append("\n")
    out.append(f"{key}={value}\n")
path.write_text("".join(out), encoding="utf-8")
PY
}

# Console containers now talk to this gateway. Django must issue and keep
# keys against the same loopback URL, including keys already stored from :4000.
set_env_value "$ROOT/.env.dev" "LITELLM_BASE_URL" "http://127.0.0.1:${HOST_PORT}"
VENV_PYTHON="$ROOT/.venv/bin/python"
if [[ ! -x "$VENV_PYTHON" ]]; then
  VENV_PYTHON="$ROOT/.venv-ci/bin/python"
fi
if [[ -x "$VENV_PYTHON" && -f "$ROOT/.env.dev" ]]; then
  ENV_FILE="$ROOT/.env.dev" DJANGO_ENV=local "$VENV_PYTHON" "$ROOT/manage.py" refresh_local_console_litellm
else
  echo "Restart Django after writing LITELLM_BASE_URL=http://127.0.0.1:${HOST_PORT} to .env.dev" >&2
fi

default_alias="$(tr -d '[:space:]' < "$DATA/openrouter-default.txt")"
echo "Local OpenRouter gateway is ready on 127.0.0.1:${HOST_PORT}"
echo "Default corporate-gateway model: ${default_alias}"
echo "Django LiteLLM URL: http://127.0.0.1:${HOST_PORT}"
echo "Restart ./scripts/dev_up.sh so Django loads LITELLM_BASE_URL from .env.dev"
