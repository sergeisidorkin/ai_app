#!/usr/bin/env bash
# Local stand-in for the production OpenCode helper.
# Production keeps sudo /opt/opencode/opencode-ctl.sh, root, davfs, and iptables.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DATA="${OPENCODE_LOCAL_ROOT:-$ROOT/deploy/opencode/data}"
SRC="$ROOT/deploy/opencode"

mkdir -p "$DATA/users" "$DATA/project-mounts-ro" "$DATA/skills"
cp "$SRC/opencode-ctl.sh" "$SRC/write-user-files.py" "$SRC/read-draft.py" \
  "$SRC/write-live-context.py" "$SRC/mount-project-ro.sh" "$DATA/"
if [[ -f "$DATA/opencode.json.template" ]]; then
  :
elif [[ -f "$SRC/opencode.json.template" ]]; then
  cp "$SRC/opencode.json.template" "$DATA/opencode.json.template"
fi
if [[ -f "$SRC/AGENTS.md" ]]; then
  cp "$SRC/AGENTS.md" "$DATA/AGENTS.md"
fi
if [[ -d "$SRC/skills" ]]; then
  cp -R "$SRC/skills/." "$DATA/skills/" 2>/dev/null || true
fi

export OPENCODE_LOCAL=1
export OPENCODE_ROOT="$DATA"
export OPENCODE_MOUNT_SCRIPT="$SRC/mount-project-local-ro.sh"
export OPENCODE_PROJECT_MOUNTS_HOST="$DATA/project-mounts-ro"

exec bash "$SRC/opencode-ctl.sh" "$@"
