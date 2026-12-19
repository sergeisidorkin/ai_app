#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${ROOT_DIR:-/opt/litellm}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/litellm.env}"
COMPOSE_FILE="${COMPOSE_FILE:-$ROOT_DIR/docker-compose.yml}"
SGLANG_COMPOSE_FILE="${SGLANG_COMPOSE_FILE:-$ROOT_DIR/docker-compose.sglang.yml}"
WAIT_TIMEOUT_SECONDS="${WAIT_TIMEOUT_SECONDS:-180}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-5}"

if [[ ! -f "$ENV_FILE" || ! -f "$COMPOSE_FILE" ]]; then
  echo "litellm-healthcheck: compose or env file is missing" >&2
  exit 1
fi

env_value() {
  local key="$1"
  python3 - "$ENV_FILE" "$key" <<'PY'
import sys
from pathlib import Path

for raw_line in Path(sys.argv[1]).read_text().splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    name, value = line.split("=", 1)
    if name.strip() == sys.argv[2]:
        print(value.strip())
        break
PY
}

compose() {
  local args=(-f "$COMPOSE_FILE")
  if [[ -f "$SGLANG_COMPOSE_FILE" ]] && docker network inspect dsh-sglang >/dev/null 2>&1; then
    args+=(-f "$SGLANG_COMPOSE_FILE")
  fi
  docker compose "${args[@]}" --env-file "$ENV_FILE" "$@"
}

port="$(env_value LITELLM_PORT)"
port="${port:-4000}"

deadline=$((SECONDS + WAIT_TIMEOUT_SECONDS))
while (( SECONDS < deadline )); do
  if curl -fsS --max-time 3 "http://127.0.0.1:${port}/health/readiness" >/dev/null 2>&1; then
    echo "litellm-healthcheck: ok"
    exit 0
  fi
  sleep "$POLL_INTERVAL_SECONDS"
done

echo "litellm-healthcheck: proxy did not become ready on 127.0.0.1:${port}" >&2
compose ps || true
exit 1
