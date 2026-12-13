#!/usr/bin/env bash
# Restore plugins and extra fonts when Document Server starts.
# sdkjs-plugins is inside the image, so a new container does not keep our copy.
set -uo pipefail

REPO_DIR="${1:-}"
CONTAINER="${ONLYOFFICE_CONTAINER:-onlyoffice-documentserver-1}"
SCRIPT="$(cd "$(dirname "$0")" && pwd)/install-plugins.sh"

if [[ -z "$REPO_DIR" || ! -x "$SCRIPT" ]]; then
  echo "usage: watch-onlyoffice.sh REPO_DIR" >&2
  exit 2
fi

restore() {
  local i
  for i in $(seq 1 36); do
    if bash "$SCRIPT" "$REPO_DIR"; then
      return 0
    fi
    sleep 5
  done
  echo "OnlyOffice restore did not succeed" >&2
  return 0
}

restore
docker events \
  --filter "container=$CONTAINER" \
  --filter event=start \
  --format '{{.Time}}' | while read -r _; do
  restore
done
