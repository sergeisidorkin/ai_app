#!/usr/bin/env bash
set -euo pipefail

# Copy Nextcloud MCP compose and guard files into NEXTCLOUD_MCP_ROOT
# without touching secrets or the tokens.db volume.
# Prints NEXTCLOUD_MCP_CHANGED=1 when the guard image or compose should be recreated.

usage() {
  echo "usage: sync-nextcloud-mcp.sh REPO_DIR NEXTCLOUD_MCP_ROOT" >&2
  exit 2
}

[[ "${1:-}" == -h || "${1:-}" == --help ]] && usage
[[ $# -eq 2 ]] || usage

REPO_DIR="$(cd "$1" && pwd)"
mkdir -p "$2"
NEXTCLOUD_MCP_ROOT="$(cd "$2" && pwd)"
SRC="$REPO_DIR/deploy/nextcloud-mcp"

if [[ ! -f "$SRC/docker-compose.yml" ]]; then
  echo "NEXTCLOUD_MCP_CHANGED=0"
  echo "repo deploy/nextcloud-mcp is missing" >&2
  exit 0
fi

FILES=(
  docker-compose.yml
  nextcloud-mcp.env.example
  sync-nextcloud-mcp.sh
  healthcheck.sh
  nginx-mcp.example.conf
  guard/Dockerfile
  guard/app.py
  guard/office_edit.py
  guard/office_create.py
)

desired="$(
  python3 - "$SRC" "${FILES[@]}" <<'PY'
from pathlib import Path
import hashlib
import sys

root = Path(sys.argv[1])
h = hashlib.sha256()
for rel in sys.argv[2:]:
    path = root / rel
    h.update(rel.encode())
    h.update(b"\0")
    if path.is_file():
        h.update(path.read_bytes())
    h.update(b"\0")
print(h.hexdigest())
PY
)"

for rel in "${FILES[@]}"; do
  [[ -f "$SRC/$rel" ]] || continue
  mkdir -p "$(dirname "$NEXTCLOUD_MCP_ROOT/$rel")"
  cp "$SRC/$rel" "$NEXTCLOUD_MCP_ROOT/$rel"
done
chmod 0755 "$NEXTCLOUD_MCP_ROOT/sync-nextcloud-mcp.sh" \
  "$NEXTCLOUD_MCP_ROOT/healthcheck.sh" 2>/dev/null || true
chmod 0644 "$NEXTCLOUD_MCP_ROOT/guard/app.py" \
  "$NEXTCLOUD_MCP_ROOT/guard/office_edit.py" \
  "$NEXTCLOUD_MCP_ROOT/guard/office_create.py" \
  "$NEXTCLOUD_MCP_ROOT/guard/Dockerfile" 2>/dev/null || true

# Never copy or replace the live secrets file.
if [[ -f "$NEXTCLOUD_MCP_ROOT/nextcloud-mcp.env" ]]; then
  chmod 600 "$NEXTCLOUD_MCP_ROOT/nextcloud-mcp.env" 2>/dev/null || true
fi

mkdir -p "$NEXTCLOUD_MCP_ROOT/data"
# Upstream image runs as uid 1000 and must write tokens.db.
chown 1000:0 "$NEXTCLOUD_MCP_ROOT/data" 2>/dev/null || true
chmod 0770 "$NEXTCLOUD_MCP_ROOT/data" 2>/dev/null || true

stamp_file="$NEXTCLOUD_MCP_ROOT/.ai-app-nextcloud-mcp.sha256"
previous=""
[[ -f "$stamp_file" ]] && previous="$(tr -d '[:space:]' < "$stamp_file")"
printf '%s\n' "$desired" > "$stamp_file"

if [[ "$desired" != "$previous" ]]; then
  echo "NEXTCLOUD_MCP_CHANGED=1"
else
  echo "NEXTCLOUD_MCP_CHANGED=0"
fi
