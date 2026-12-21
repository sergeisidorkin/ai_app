#!/usr/bin/env bash
# Local stand-in for mount-project-ro.sh. It does not use davfs or sudo.
# Production keeps /opt/opencode/mount-project-ro.sh.
#
# Usage: mount-project-local-ro.sh mount <project_id> <disk-path>
set -euo pipefail

if [[ "${1:-}" != "mount" || -z "${2:-}" || -z "${3:-}" ]]; then
  printf '%s\n' "usage: mount-project-local-ro.sh mount <project_id> <disk-path>" >&2
  exit 1
fi

root="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ -f "$root/.env.dev" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$root/.env.dev"
  set +a
fi
export OPENCODE_PROJECT_MOUNTS_HOST="${OPENCODE_PROJECT_MOUNTS_HOST:-$root/deploy/opencode/data/project-mounts-ro}"
export PYTHONPATH="${root}${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m projects_app.local_opencode_mount mount "$2" "$3"
