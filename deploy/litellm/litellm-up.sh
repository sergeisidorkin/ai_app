#!/usr/bin/env bash
set -euo pipefail

# Start or refresh the LiteLLM stack. Never reads or writes secret values
# beyond passing the existing env file to Compose.

ROOT_DIR="${ROOT_DIR:-/opt/litellm}"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/litellm.env}"
COMPOSE_FILE="${COMPOSE_FILE:-$ROOT_DIR/docker-compose.yml}"
SGLANG_COMPOSE_FILE="${SGLANG_COMPOSE_FILE:-$ROOT_DIR/docker-compose.sglang.yml}"
RECREATE_PROXY="${RECREATE_PROXY:-0}"

if [[ ! -f "$ENV_FILE" || ! -f "$COMPOSE_FILE" ]]; then
  echo "litellm-up: compose or env file is missing" >&2
  exit 1
fi

compose() {
  local args=(-f "$COMPOSE_FILE")
  if [[ -f "$SGLANG_COMPOSE_FILE" ]] && docker network inspect dsh-sglang >/dev/null 2>&1; then
    args+=(-f "$SGLANG_COMPOSE_FILE")
  fi
  docker compose "${args[@]}" --env-file "$ENV_FILE" "$@"
}

cd "$ROOT_DIR"
compose up -d
if [[ "$RECREATE_PROXY" == "1" ]]; then
  compose up -d --force-recreate --no-deps litellm
fi
"$ROOT_DIR/litellm-healthcheck.sh"
