#!/usr/bin/env bash
set -euo pipefail

port="${OPENCODE_PORT:-4096}"
password="${OPENCODE_PASSWORD:-}"
if [[ -z "$password" ]]; then
  echo "OPENCODE_PASSWORD is empty" >&2
  exit 1
fi
curl -fsS --max-time 3 -u "opencode:${password}" "http://127.0.0.1:${port}/api/info" >/dev/null
