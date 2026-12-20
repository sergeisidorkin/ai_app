#!/usr/bin/env bash
set -euo pipefail

# Copy LiteLLM compose artifacts from a repo checkout into LITELLM_ROOT
# without touching secrets or the Postgres volume. Prints LITELLM_CHANGED=1
# when the proxy should be recreated.

usage() {
  echo "usage: sync-litellm.sh REPO_DIR LITELLM_ROOT" >&2
  exit 2
}

[[ "${1:-}" == -h || "${1:-}" == --help ]] && usage
[[ $# -eq 2 ]] || usage

REPO_DIR="$(cd "$1" && pwd)"
mkdir -p "$2"
LITELLM_ROOT="$(cd "$2" && pwd)"
SRC="$REPO_DIR/deploy/litellm"
GENERATED_STAMP="$LITELLM_ROOT/.ai-app-console-catalog.generated"

if [[ ! -f "$SRC/docker-compose.yml" ]]; then
  echo "LITELLM_CHANGED=0"
  echo "repo deploy/litellm is missing" >&2
  exit 0
fi

FILES=(
  docker-compose.yml
  docker-compose.sglang.yml
  litellm-healthcheck.sh
  litellm-up.sh
  sync-litellm.sh
  litellm-compose.service.example
  litellm.env.example
  console_model_catalog.py
  console-model-seed.json
  refresh-model-inventory.py
  publish-console-models.py
  console-models-ctl.sh
  console-models-refresh.service
  console-models-refresh.timer
  ai-app-console-models.sudoers
)

# The git YAML is only a bootstrap catalog. After the first successful
# publish, the live file is generated and must not be overwritten.
if [[ ! -f "$GENERATED_STAMP" ]]; then
  FILES+=(litellm-config.yaml)
fi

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
  mkdir -p "$(dirname "$LITELLM_ROOT/$rel")"
  cp "$SRC/$rel" "$LITELLM_ROOT/$rel"
done
chmod 0755 "$LITELLM_ROOT/litellm-healthcheck.sh" \
  "$LITELLM_ROOT/litellm-up.sh" "$LITELLM_ROOT/sync-litellm.sh" \
  "$LITELLM_ROOT/refresh-model-inventory.py" \
  "$LITELLM_ROOT/publish-console-models.py" \
  "$LITELLM_ROOT/console-models-ctl.sh" 2>/dev/null || true
chmod 0644 "$LITELLM_ROOT/console_model_catalog.py" \
  "$LITELLM_ROOT/console-model-seed.json" 2>/dev/null || true

# Never copy or replace the live secrets file.
if [[ -f "$LITELLM_ROOT/litellm.env" ]]; then
  chmod 600 "$LITELLM_ROOT/litellm.env" 2>/dev/null || true
fi

stamp_file="$LITELLM_ROOT/.ai-app-litellm.sha256"
previous=""
[[ -f "$stamp_file" ]] && previous="$(tr -d '[:space:]' < "$stamp_file")"
printf '%s\n' "$desired" > "$stamp_file"

if [[ "$desired" != "$previous" ]]; then
  echo "LITELLM_CHANGED=1"
else
  echo "LITELLM_CHANGED=0"
fi
