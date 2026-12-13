#!/usr/bin/env bash
# Copy the project AI panel into OnlyOffice Document Server.
# A new GUID is enough: plugins.json is not pinned by the api.js cache.
set -euo pipefail

REPO_DIR="${1:-}"
if [[ -z "$REPO_DIR" || ! -d "$REPO_DIR/onlyoffice/ai-panel" ]]; then
  echo "usage: install-ai-panel.sh REPO_DIR" >&2
  exit 2
fi

GUID='asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}'
SRC="$REPO_DIR/onlyoffice/ai-panel"
HOST_DIR="/opt/onlyoffice/plugins/$GUID"
CONTAINER="${ONLYOFFICE_CONTAINER:-onlyoffice-documentserver-1}"
PORT="${ONLYOFFICE_PORT:-8088}"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is not installed — skip OnlyOffice plugin"
  exit 0
fi
if ! docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "container $CONTAINER is absent — skip OnlyOffice plugin"
  exit 0
fi

mkdir -p "$HOST_DIR"
cp -R "$SRC/." "$HOST_DIR/"
docker exec "$CONTAINER" mkdir -p "/var/www/onlyoffice/documentserver/sdkjs-plugins/$GUID"
docker cp "$HOST_DIR/." "$CONTAINER:/var/www/onlyoffice/documentserver/sdkjs-plugins/$GUID/"
docker exec "$CONTAINER" bash -lc "cd '/var/www/onlyoffice/documentserver/sdkjs-plugins/$GUID' && \
  gzip -c -n config.json > config.json.gz && \
  gzip -c -n index.html > index.html.gz && \
  gzip -c -n scripts/panel.js > scripts/panel.js.gz"

curl --fail --silent --show-error "http://127.0.0.1:${PORT}/sdkjs-plugins/${GUID}/config.json" \
  | grep -q '7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1'
echo "OnlyOffice project panel is served"
