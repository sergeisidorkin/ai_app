#!/usr/bin/env bash
# Local stand-in for mount-project-webdav.sh. It does not use davfs or sudo.
# The folder is copied from the local Nextcloud data directory into the DSH
# project-mounts tree. Production keeps /opt/dsh/mount-project-webdav.sh.
#
# Usage: mount-project-local.sh mount <32-hex-token> <disk-path> [env-file]
set -euo pipefail

if [[ "${1:-}" != "mount" || -z "${2:-}" || -z "${3:-}" ]]; then
  printf '%s\n' "usage: mount-project-local.sh mount <token> <disk-path> [env-file]" >&2
  exit 1
fi

if [[ -n "${4:-}" ]]; then
  [[ -f "$4" ]] || { printf '%s\n' "env file is missing" >&2; exit 1; }
  set -a
  # shellcheck disable=SC1090
  source "$4"
  set +a
fi

root="$(cd "$(dirname "$0")/../.." && pwd)"
export PYTHONPATH="${root}${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m projects_app.local_dsh_mount mount "$2" "$3"
