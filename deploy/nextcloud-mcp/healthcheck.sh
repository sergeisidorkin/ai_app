#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${ROOT_DIR:-/opt/nextcloud-mcp}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/nextcloud-mcp.env}"
WAIT_TIMEOUT_SECONDS="${WAIT_TIMEOUT_SECONDS:-180}"
POLL_INTERVAL_SECONDS="${POLL_INTERVAL_SECONDS:-5}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "nextcloud-mcp-healthcheck: env file is missing" >&2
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

guard_port="$(env_value NEXTCLOUD_MCP_GUARD_PORT)"
guard_port="${guard_port:-4050}"
mcp_port="$(env_value NEXTCLOUD_MCP_PORT)"
mcp_port="${mcp_port:-4051}"

# The socket check is optional. Deploy starts MCP before gunicorn restart,
# so the preliminary healthcheck must succeed even when the socket is down.
REQUIRE_DJANGO_SOCKET="${REQUIRE_DJANGO_SOCKET:-0}"

guard_sees_django_socket() {
  local container
  container="$(docker ps --filter name=nextcloud-mcp-guard --format '{{.Names}}' | head -n 1)"
  if [[ -z "$container" ]]; then
    return 1
  fi
  docker exec "$container" test -S /run/ai_app/ai_app.sock
}

deadline=$((SECONDS + WAIT_TIMEOUT_SECONDS))
while (( SECONDS < deadline )); do
  if curl -fsS --max-time 3 "http://127.0.0.1:${guard_port}/health" >/dev/null 2>&1; then
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:${mcp_port}/mcp" || true)"
    socket_ok=1
    if [[ "$REQUIRE_DJANGO_SOCKET" == "1" ]] && ! guard_sees_django_socket; then
      socket_ok=0
    fi
    if [[ "$code" != "000" && -n "$code" && "$socket_ok" == "1" ]]; then
      echo "nextcloud-mcp-healthcheck: ok"
      exit 0
    fi
  fi
  sleep "$POLL_INTERVAL_SECONDS"
done

if [[ "$REQUIRE_DJANGO_SOCKET" == "1" ]]; then
  echo "nextcloud-mcp-healthcheck: guard, upstream, or Django unix socket did not become ready" >&2
else
  echo "nextcloud-mcp-healthcheck: guard or upstream did not become ready" >&2
fi
exit 1
