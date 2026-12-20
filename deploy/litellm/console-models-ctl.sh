#!/usr/bin/env bash
set -euo pipefail

# Root helper for live console model refresh and publish.
# Never prints provider keys or LiteLLM master/virtual keys.

usage() {
  echo "usage: console-models-ctl.sh refresh|import|publish|sync" >&2
  exit 2
}

[[ "${1:-}" == -h || "${1:-}" == --help ]] && usage
[[ $# -eq 1 ]] || usage

CMD="$1"
case "$CMD" in
  refresh|import|publish|sync) ;;
  *) usage ;;
esac

ROOT_DIR="${LITELLM_ROOT:-/opt/litellm}"
CONF_FILE="${CONSOLE_MODELS_ENV:-$ROOT_DIR/console-models.env}"
if [[ -f "$CONF_FILE" ]]; then
  # shellcheck disable=SC1090
  set -a
  . "$CONF_FILE"
  set +a
fi

APP_USER="${APP_USER:-sergei}"
REPO_DIR="${REPO_DIR:-/home/sergei/ai_appdir/ai_app}"
VENV_PYTHON="${VENV_PYTHON:-/home/sergei/ai_appdir/ai_appenv/bin/python}"
# Django prod.env and LiteLLM litellm.env are different files. Never reuse
# ENV_FILE for the gateway: console-models.env and prod.env may export it.
DJANGO_ENV_FILE="${DJANGO_ENV_FILE:-${ENV_FILE:-/home/sergei/ai_appdir/env/prod.env}}"
LITELLM_ENV_FILE="${LITELLM_ENV_FILE:-$ROOT_DIR/litellm.env}"
INVENTORY="${INVENTORY:-$ROOT_DIR/model-inventory.json}"
SEED_FILE="${SEED_FILE:-$ROOT_DIR/console-model-seed.json}"
CONFIG_FILE="${CONFIG_FILE:-$ROOT_DIR/litellm-config.yaml}"
STAMP_FILE="${STAMP_FILE:-$ROOT_DIR/.ai-app-console-catalog.generated}"

run_django() {
  if [[ ! -x "$VENV_PYTHON" || ! -d "$REPO_DIR" || ! -f "$DJANGO_ENV_FILE" ]]; then
    echo "console-models-ctl: Django runtime is missing" >&2
    return 1
  fi
  sudo -u "$APP_USER" -H env \
    DJANGO_SETTINGS_MODULE=settings \
    DJANGO_ENV="${DJANGO_ENV:-prod}" \
    READ_DOTENV=False \
    ENV_FILE="$DJANGO_ENV_FILE" \
    PYTHONPATH="$REPO_DIR" \
    CONSOLE_MODELS_INVENTORY="$INVENTORY" \
    CONSOLE_MODELS_SEED="$SEED_FILE" \
    bash -c '
      set -euo pipefail
      set -a
      . "$1"
      set +a
      cd "$2"
      shift 2
      exec "$@"
    ' bash "$DJANGO_ENV_FILE" "$REPO_DIR" "$VENV_PYTHON" -m django "$@"
}

refresh() {
  python3 "$ROOT_DIR/refresh-model-inventory.py" \
    --env-file "$LITELLM_ENV_FILE" \
    --inventory "$INVENTORY"
}

import_models() {
  run_django sync_console_models --inventory "$INVENTORY" --seed "$SEED_FILE"
}

publish_and_reload() {
  local tmp out
  tmp="$(mktemp)"
  run_django dump_enabled_console_models > "$tmp"
  out="$(
    python3 "$ROOT_DIR/publish-console-models.py" \
      --inventory "$INVENTORY" \
      --enabled-file "$tmp" \
      --seed "$SEED_FILE" \
      --output "$CONFIG_FILE" \
      --stamp "$STAMP_FILE"
  )"
  rm -f "$tmp"
  echo "$out"
  chmod 644 "$CONFIG_FILE" "$STAMP_FILE" 2>/dev/null || true
  if echo "$out" | grep -q 'LITELLM_CATALOG_CHANGED=1'; then
    if [[ -x "$ROOT_DIR/litellm-up.sh" ]]; then
      ROOT_DIR="$ROOT_DIR" ENV_FILE="$LITELLM_ENV_FILE" RECREATE_PROXY=1 \
        bash "$ROOT_DIR/litellm-up.sh"
    fi
  fi
  run_django sync_console_key_models
}

case "$CMD" in
  refresh) refresh ;;
  import) import_models ;;
  publish) publish_and_reload ;;
  sync)
    refresh
    import_models
    publish_and_reload
    ;;
esac
