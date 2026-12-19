#!/usr/bin/env bash
set -euo pipefail

# Copy OpenCode host files from a repo checkout into OPENCODE_ROOT
# without touching per-user volumes or project mounts.
# Prints OPENCODE_SHA256 and OPENCODE_CHANGED=1 when the image should be rebuilt.
# The checksum stamp is written by Deploy only after a successful image build.

usage() {
  echo "usage: sync-opencode.sh REPO_DIR OPENCODE_ROOT" >&2
  exit 2
}

[[ "${1:-}" == -h || "${1:-}" == --help ]] && usage
[[ $# -eq 2 ]] || usage

REPO_DIR="$(cd "$1" && pwd)"
mkdir -p "$2"
OPENCODE_ROOT="$(cd "$2" && pwd)"
SRC="$REPO_DIR/deploy/opencode"

if [[ ! -f "$SRC/Dockerfile" ]]; then
  echo "OPENCODE_CHANGED=0"
  echo "repo deploy/opencode is missing" >&2
  exit 0
fi

FILES=(
  Dockerfile
  .dockerignore
  docker-entrypoint.sh
  container-healthcheck.sh
  sync-opencode.sh
  opencode-ctl.sh
  write-user-files.py
  read-draft.py
  mount-project-ro.sh
  opencode.json.template
  opencode.env.example
  ai-app-opencode-ctl.sudoers
  opencode-idle-reaper.service
  opencode-idle-reaper.timer
  opencode-publish-firewall.sh
  opencode-publish-firewall.service
  nginx-ai.example.conf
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
skills = root / "skills"
if skills.is_dir():
    for path in sorted(item for item in skills.rglob("*") if item.is_file()):
        rel = path.relative_to(root).as_posix()
        h.update(rel.encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
print(h.hexdigest())
PY
)"

for rel in "${FILES[@]}"; do
  [[ -f "$SRC/$rel" ]] || continue
  mkdir -p "$(dirname "$OPENCODE_ROOT/$rel")"
  cp "$SRC/$rel" "$OPENCODE_ROOT/$rel"
done
chmod 0755 \
  "$OPENCODE_ROOT/docker-entrypoint.sh" \
  "$OPENCODE_ROOT/container-healthcheck.sh" \
  "$OPENCODE_ROOT/sync-opencode.sh" \
  "$OPENCODE_ROOT/opencode-ctl.sh" \
  "$OPENCODE_ROOT/write-user-files.py" \
  "$OPENCODE_ROOT/read-draft.py" \
  "$OPENCODE_ROOT/mount-project-ro.sh" \
  "$OPENCODE_ROOT/opencode-publish-firewall.sh" 2>/dev/null || true
chown root:root "$OPENCODE_ROOT/opencode-ctl.sh" "$OPENCODE_ROOT/mount-project-ro.sh" "$OPENCODE_ROOT/opencode-publish-firewall.sh" 2>/dev/null || true

if [[ -d "$SRC/skills" ]]; then
  mkdir -p "$OPENCODE_ROOT/skills"
  cp -R "$SRC/skills/." "$OPENCODE_ROOT/skills/"
fi

stamp_file="$OPENCODE_ROOT/.ai-app-opencode.sha256"
previous=""
[[ -f "$stamp_file" ]] && previous="$(tr -d '[:space:]' < "$stamp_file")"

echo "OPENCODE_SHA256=$desired"
if [[ "$desired" != "$previous" ]]; then
  echo "OPENCODE_CHANGED=1"
else
  echo "OPENCODE_CHANGED=0"
fi
