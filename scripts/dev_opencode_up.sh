#!/usr/bin/env bash
# Prepare the local personal OpenCode stand. Does not touch /opt/opencode,
# production networks, or the production linux-x64 image build on the server.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/deploy/opencode"
DATA="$SRC/data"
LITELLM_CONTAINER="${LITELLM_CONTAINER:-imcmontanai-litellm-1}"

load_env_file() {
  local file="$1"
  [[ -f "$file" ]] || return 0
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}

load_env_file "$ROOT/.env"
load_env_file "$ROOT/.env.dev"

upsert_env_value() {
  local file="$1"
  local key="$2"
  local value="$3"
  [[ -f "$file" ]] || return 0
  UPSERT_ENV_VALUE="$value" python3 - "$file" "$key" <<'PY'
import os
import sys
from pathlib import Path

path = Path(sys.argv[1])
key = sys.argv[2]
value = os.environ.get("UPSERT_ENV_VALUE", "")
text = path.read_text(encoding="utf-8")
lines = text.splitlines(keepends=True)
found = False
changed = False
out = []
for line in lines:
    raw = line.rstrip("\r\n")
    ending = line[len(raw):]
    if raw.startswith(f"{key}="):
        found = True
        current = raw.split("=", 1)[1].strip().strip('"').strip("'")
        if current:
            out.append(line)
        else:
            out.append(f"{key}={value}{ending}")
            changed = True
    else:
        out.append(line)
if not found:
    if text and not text.endswith(("\n", "\r\n")):
        out.append("\n")
    out.append(f"{key}={value}\n")
    changed = True
if changed:
    path.write_text("".join(out), encoding="utf-8")
PY
}

if [[ -z "${LITELLM_MASTER_KEY:-}" ]] && docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
  LITELLM_MASTER_KEY="$(docker exec "$LITELLM_CONTAINER" printenv LITELLM_MASTER_KEY || true)"
fi
if [[ -n "${LITELLM_MASTER_KEY:-}" ]]; then
  upsert_env_value "$ROOT/.env" "LITELLM_MASTER_KEY" "$LITELLM_MASTER_KEY"
  upsert_env_value "$ROOT/.env.dev" "LITELLM_MASTER_KEY" "$LITELLM_MASTER_KEY"
fi

if [[ -z "${MCP_GUARD_INTERNAL_TOKEN:-}" ]]; then
  MCP_GUARD_INTERNAL_TOKEN="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
)"
fi
upsert_env_value "$ROOT/.env" "MCP_GUARD_INTERNAL_TOKEN" "$MCP_GUARD_INTERNAL_TOKEN"
upsert_env_value "$ROOT/.env.dev" "MCP_GUARD_INTERNAL_TOKEN" "$MCP_GUARD_INTERNAL_TOKEN"
upsert_env_value "$ROOT/.env.dev" "OPENROUTER_API_BASE" "https://llm-relay-dev.imcmontanai.ru/api/v1"
upsert_env_value "$ROOT/.env.dev" "OPENROUTER_API_KEY" ""

mkdir -p "$DATA/users" "$DATA/project-mounts-ro" "$DATA/skills"
cp "$SRC/AGENTS.md" "$DATA/AGENTS.md"

LOCAL_MODEL="${OPENCODE_LOCAL_MODEL:-local-main}"
set +e
bash "$ROOT/scripts/dev_openrouter_up.sh"
openrouter_status=$?
set -e
if [[ "$openrouter_status" -eq 0 ]]; then
  if [[ -z "${OPENCODE_LOCAL_MODEL:-}" && -f "$DATA/openrouter-default.txt" ]]; then
    LOCAL_MODEL="$(tr -d '[:space:]' < "$DATA/openrouter-default.txt")"
  fi
elif [[ "$openrouter_status" -eq 3 ]]; then
  echo "Local OpenRouter key is empty. Put the stand relay bearer in .env.dev as OPENROUTER_API_KEY, then rerun ./scripts/dev_opencode_up.sh"
  if docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
    if ! docker inspect -f '{{json .NetworkSettings.Networks}}' "$LITELLM_CONTAINER" | grep -q 'opencode-llm'; then
      docker network connect --alias litellm opencode-llm "$LITELLM_CONTAINER"
    fi
  fi
else
  exit "$openrouter_status"
fi

python3 - "$SRC/opencode.json.template" "$DATA/opencode.json.template" "$LOCAL_MODEL" <<'PY'
import json, sys
from pathlib import Path
src, dest, model = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
payload = json.loads(src.read_text(encoding="utf-8"))
payload["model"] = f"corporate-gateway/{model}"
payload["mcp"]["servers"]["nextcloud"]["url"] = "http://nextcloud-mcp-guard:4050/mcp"
dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

if ! docker network inspect opencode-llm >/dev/null 2>&1; then
  docker network create --internal opencode-llm >/dev/null
fi
if ! docker network inspect opencode-publish >/dev/null 2>&1; then
  docker network create opencode-publish >/dev/null
fi

if [[ "$openrouter_status" -eq 0 ]]; then
  if docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
    if docker inspect -f '{{json .NetworkSettings.Networks}}' "$LITELLM_CONTAINER" | grep -q 'opencode-llm'; then
      docker network disconnect opencode-llm "$LITELLM_CONTAINER" >/dev/null
    fi
  fi
elif docker inspect "$LITELLM_CONTAINER" >/dev/null 2>&1; then
  if ! docker inspect -f '{{json .NetworkSettings.Networks}}' "$LITELLM_CONTAINER" | grep -q 'opencode-llm'; then
    docker network connect --alias litellm opencode-llm "$LITELLM_CONTAINER"
  fi
else
  echo "LiteLLM container $LITELLM_CONTAINER is not running." >&2
  exit 1
fi

ARCH="$(docker version --format '{{.Server.Arch}}')"
DOCKERFILE="$SRC/Dockerfile"
PLATFORM_ARGS=()
if [[ "$ARCH" == "arm64" || "$ARCH" == "aarch64" ]]; then
  DOCKERFILE="$SRC/Dockerfile.local"
fi

# Rebuild when branding or the local image inputs change. Production Deploy
# does the same from the OpenCode checksum; this script stays local-only.
image_stamp="$DATA/.imc-opencode.sha256"
desired_image_sha="$(
  python3 - "$SRC" "$DOCKERFILE" <<'PY'
import hashlib
import sys
from pathlib import Path

src = Path(sys.argv[1])
dockerfile = Path(sys.argv[2])
digest = hashlib.sha256()
for path in (dockerfile, src / "docker-entrypoint.sh", src / "brand-proxy.py"):
    digest.update(path.name.encode("utf-8"))
    digest.update(path.read_bytes())
branding = src / "branding"
for path in sorted(item for item in branding.rglob("*") if item.is_file()):
    digest.update(str(path.relative_to(branding)).encode("utf-8"))
    digest.update(path.read_bytes())
print(digest.hexdigest())
PY
)"
previous_image_sha=""
if [[ -f "$image_stamp" ]]; then
  previous_image_sha="$(tr -d '[:space:]' < "$image_stamp")"
fi
if ! docker image inspect imc-opencode:2.6.4 >/dev/null 2>&1 || [[ "$desired_image_sha" != "$previous_image_sha" ]]; then
  echo "Building local imc-opencode:2.6.4"
  docker build -t imc-opencode:2.6.4 -f "$DOCKERFILE" "$SRC"
  printf '%s\n' "$desired_image_sha" > "$image_stamp"
fi

if [[ "$openrouter_status" -eq 0 ]]; then
  python3 - "$DATA" <<'PY'
import os
import sys
from pathlib import Path

data = Path(sys.argv[1])
template = (data / "opencode.json.template").read_text(encoding="utf-8")
users = data / "users"
if users.is_dir():
    for dest in sorted(users.glob("u-*")):
        config = dest / "config" / "opencode.json"
        if not dest.is_dir() or dest.is_symlink():
            continue
        config.parent.mkdir(parents=True, exist_ok=True)
        if config.exists() and (config.is_symlink() or not config.is_file()):
            config.unlink()
        config.write_text(template, encoding="utf-8")
        os.chmod(config, 0o600)
        try:
            os.chown(config, 1000, 1000)
        except PermissionError:
            pass
PY
  for name in $(docker ps --format '{{.Names}}' | grep '^opencode-u-' || true); do
    docker restart "$name" >/dev/null
  done
fi

if ! curl -fsS --max-time 2 http://127.0.0.1:8010/ >/dev/null 2>&1; then
  nohup python3 "$SRC/local_console_proxy.py" >/tmp/ai-console-local-proxy.log 2>&1 &
  echo $! >/tmp/ai-console-local-proxy.pid
fi

cat <<'EOF'

Local OpenCode stand is ready.
Django app:          http://127.0.0.1:8000
Console proxy:       http://127.0.0.1:8010
Start Django with:   ./scripts/dev_up.sh
Then open:           http://127.0.0.1:8000/ai-console/
OnlyOffice panel:    open a project docx from local Nextcloud
EOF
if [[ "$openrouter_status" -eq 0 ]]; then
  echo "OpenRouter relay:    https://llm-relay-dev.imcmontanai.ru/api/v1"
  echo "Default model:       corporate-gateway/${LOCAL_MODEL}"
fi
