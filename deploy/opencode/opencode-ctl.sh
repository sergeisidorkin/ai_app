#!/usr/bin/env bash
# Narrow root helper for personal OpenCode containers.
# Django never receives the Docker socket. Secrets arrive on stdin, not argv.
set -euo pipefail

ROOT_DIR="${OPENCODE_ROOT:-/opt/opencode}"
IMAGE_NAME="${OPENCODE_IMAGE:-imc-opencode}"
IMAGE_TAG="${OPENCODE_VERSION:-2.6.4}"
NETWORK_NAME="${OPENCODE_NETWORK:-opencode-llm}"
PUBLISH_NETWORK="${OPENCODE_PUBLISH_NETWORK:-opencode-publish}"
PUBLISH_BRIDGE="${OPENCODE_PUBLISH_BRIDGE:-br-opencode-pub}"
PORT_BASE="${OPENCODE_PORT_BASE:-4100}"
CONTAINER_PORT=4096
DRY_RUN="${OPENCODE_CTL_DRY_RUN:-0}"
LOCAL_MODE="${OPENCODE_LOCAL:-0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FILES_PY="$SCRIPT_DIR/write-user-files.py"
DRAFT_PY="$SCRIPT_DIR/read-draft.py"
LIVE_PY="$SCRIPT_DIR/write-live-context.py"
MOUNT_SCRIPT="${OPENCODE_MOUNT_SCRIPT:-$ROOT_DIR/mount-project-ro.sh}"
# Production always runs the console as 1000:1000. Local non-root mode
# matches the developer UID so 0700/0600 bind mounts stay readable.
CONTAINER_USER="1000:1000"
if [[ "$LOCAL_MODE" == "1" && "$(id -u)" -ne 0 ]]; then
  CONTAINER_USER="$(id -u):$(id -g)"
fi

# Local stand-in only. Production keeps /opt/opencode, root, and the publish firewall.
if [[ "$LOCAL_MODE" == "1" && "$ROOT_DIR" == "/opt/opencode" ]]; then
  printf '%s\n' "OPENCODE_LOCAL cannot be used with /opt/opencode" >&2
  exit 1
fi

log() { printf '%s\n' "$*" >&2; }
fail() { log "$*"; exit 1; }

usage() {
  cat >&2 <<'EOF'
usage:
  opencode-ctl.sh ensure <user_id> <slot>
  opencode-ctl.sh touch <user_id>
  opencode-ctl.sh stop <user_id>
  opencode-ctl.sh status <user_id>
  opencode-ctl.sh sync-mounts <user_id>
  opencode-ctl.sh reap-idle [max_idle_sec]
  opencode-ctl.sh list-drafts <user_id>
  opencode-ctl.sh read-draft <user_id> <name>
  opencode-ctl.sh write-live-context <user_id> <file_key>
  opencode-ctl.sh set-internet <user_id> <on|off>
EOF
  exit 2
}

require_root_unless_dry() {
  if [[ "$DRY_RUN" == "1" || "$LOCAL_MODE" == "1" ]]; then
    return 0
  fi
  if [[ "$(id -u)" -ne 0 ]]; then
    fail "opencode-ctl.sh must run as root"
  fi
}

valid_user_id() {
  [[ "${1:-}" =~ ^[1-9][0-9]*$ ]] || fail "user_id must be a positive integer"
}

valid_slot() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] || fail "slot must be an integer"
  (( "$1" >= 0 && "$1" <= 99 )) || fail "slot must be in 0..99"
}

valid_idle() {
  [[ "${1:-}" =~ ^[1-9][0-9]*$ ]] || fail "max_idle_sec must be a positive integer"
}

valid_file_key() {
  [[ "${1:-}" =~ ^[0-9a-f]{64}$ ]] || fail "file_key must be 64 hex characters"
}

valid_draft_name() {
  local name="${1:-}"
  [[ -n "$name" ]] || fail "draft name is required"
  [[ "$name" != *"/"* && "$name" != *"\\"* && "$name" != *$'\n'* ]] || fail "draft name is invalid"
  [[ "$name" != "." && "$name" != ".." ]] || fail "draft name is invalid"
}

user_dir() {
  printf '%s/users/u-%s\n' "$ROOT_DIR" "$1"
}

container_name() {
  printf 'opencode-u-%s\n' "$1"
}

host_port() {
  printf '%s\n' "$((PORT_BASE + $1))"
}

safe_project_name() {
  python3 - "$1" "$2" <<'PY'
import re
import sys

project_id = sys.argv[1]
raw = sys.argv[2]
cleaned = re.sub(r"[\\/\n\r\t]+", " ", raw).strip()
cleaned = cleaned.replace("..", "")
cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
if not cleaned:
    cleaned = f"project-{project_id}"
print(cleaned[:120])
PY
}

read_descriptor() {
  python3 -c '
import json, sys
raw = sys.stdin.read()
if not raw.strip():
    raise SystemExit("stdin JSON descriptor is required")
try:
    data = json.loads(raw)
except json.JSONDecodeError as exc:
    raise SystemExit(f"stdin is not valid JSON: {exc}") from exc
if not isinstance(data, dict):
    raise SystemExit("stdin JSON must be an object")
password = str(data.get("opencode_password") or "").strip()
key = str(data.get("litellm_virtual_key") or "").strip()
projects = data.get("projects") or []
if not isinstance(projects, list):
    raise SystemExit("projects must be a list")
clean = []
for item in projects:
    if not isinstance(item, dict):
        raise SystemExit("each project must be an object")
    project_id = str(item.get("id") or "").strip()
    disk_path = str(item.get("disk_path") or "").strip()
    name = str(item.get("name") or item.get("code_and_name") or project_id)
    if not project_id.isdigit() or project_id.startswith("0"):
        raise SystemExit("project id must be a positive integer")
    if not disk_path.startswith("/") or ".." in disk_path or "\n" in disk_path:
        raise SystemExit("project disk_path is invalid")
    clean.append({"id": project_id, "disk_path": disk_path, "name": name})
print(json.dumps({
    "opencode_password": password,
    "litellm_virtual_key": key,
    "projects": clean,
    "internet_enabled": bool(data.get("internet_enabled")),
}, ensure_ascii=False))
'
}

write_user_files() {
  local user_id="$1"
  local slot="$2"
  local descriptor="$3"
  local dest
  dest="$(user_dir "$user_id")"
  [[ -f "$FILES_PY" ]] || fail "write-user-files.py is missing"
  # Descriptor stays on stdin. The helper replaces symlinks instead of following them.
  printf '%s' "$descriptor" | python3 "$FILES_PY" write "$dest" "$slot" "$ROOT_DIR/opencode.json.template"
}

load_runtime_value() {
  local file="$1"
  local key="$2"
  [[ -f "$FILES_PY" ]] || fail "write-user-files.py is missing"
  python3 "$FILES_PY" read-value "$file" "$key"
}

ensure_mounts() {
  local descriptor="$1"
  local project_id disk_path
  while IFS=$'\t' read -r project_id disk_path; do
    [[ -n "$project_id" ]] || continue
    if [[ "$DRY_RUN" == "1" ]]; then
      OPENCODE_MOUNT_DRY_RUN=1 "$MOUNT_SCRIPT" mount "$project_id" "$disk_path" >/dev/null
    else
      "$MOUNT_SCRIPT" mount "$project_id" "$disk_path" >/dev/null
    fi
  done < <(python3 - "$descriptor" <<'PY'
import json, sys
data = json.loads(sys.argv[1])
for item in data["projects"]:
    print(f"{item['id']}\t{item['disk_path']}")
PY
)
}

slot_owner() {
  local wanted_slot="$1"
  local wanted_user="$2"
  local runtime slot
  shopt -s nullglob
  for runtime in "$ROOT_DIR"/users/u-*/runtime.env; do
    slot="$(load_runtime_value "$runtime" OPENCODE_SLOT)"
    if [[ "$slot" == "$wanted_slot" ]]; then
      local owner
      owner="$(basename "$(dirname "$runtime")")"
      owner="${owner#u-}"
      if [[ "$owner" != "$wanted_user" ]]; then
        printf '%s\n' "$owner"
        return 0
      fi
    fi
  done
}

container_running() {
  local name="$1"
  docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null | grep -qx true
}

network_is_internal() {
  docker network inspect -f '{{.Internal}}' "$1" 2>/dev/null
}

require_console_networks() {
  docker network inspect "$NETWORK_NAME" >/dev/null 2>&1 \
    || fail "docker network $NETWORK_NAME is missing"
  docker network inspect "$PUBLISH_NETWORK" >/dev/null 2>&1 \
    || fail "docker network $PUBLISH_NETWORK is missing"
  [[ "$(network_is_internal "$NETWORK_NAME")" == "true" ]] \
    || fail "docker network $NETWORK_NAME must stay internal"
  [[ "$(network_is_internal "$PUBLISH_NETWORK")" == "false" ]] \
    || fail "docker network $PUBLISH_NETWORK must not be internal"
  if [[ "$LOCAL_MODE" == "1" ]]; then
    return 0
  fi
  local publish_bridge
  publish_bridge="$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$PUBLISH_NETWORK")"
  [[ "$publish_bridge" == "$PUBLISH_BRIDGE" ]] \
    || fail "docker network $PUBLISH_NETWORK must use bridge $PUBLISH_BRIDGE"
  iptables -C DOCKER-USER -i "$PUBLISH_BRIDGE" -j OPENCODE-PUB-FWD >/dev/null 2>&1 \
    || fail "opencode-publish outbound firewall is missing"
  iptables -C INPUT -i "$PUBLISH_BRIDGE" -j OPENCODE-PUB-IN >/dev/null 2>&1 \
    || fail "opencode-publish host firewall is missing"
}

wait_healthy() {
  local port="$1"
  local password="$2"
  local i
  for i in $(seq 1 40); do
    if curl -fsS --max-time 2 -u "opencode:${password}" "http://127.0.0.1:${port}/api/info" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  fail "OpenCode did not become ready on 127.0.0.1:${port}"
}

wait_for_model() {
  local port="$1"
  local password="$2"
  local i
  # Local OpenRouter catalogs are large. /api/info can succeed before discovery finishes.
  for i in $(seq 1 80); do
    if curl -fsS --max-time 2 -u "opencode:${password}" "http://127.0.0.1:${port}/api/model/default" \
      | python3 -c 'import json,sys; data=(json.load(sys.stdin).get("data") or {}); raise SystemExit(0 if data.get("id") else 1)'; then
      return 0
    fi
    sleep 0.25
  done
  fail "OpenCode model catalog did not become ready on 127.0.0.1:${port}"
}

config_digest() {
  local dest="$1"
  python3 - "$dest/config/opencode.json" <<'PY'
import hashlib, sys
from pathlib import Path
path = Path(sys.argv[1])
print(hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "")
PY
}

project_binds() {
  local descriptor="$1"
  python3 - "$descriptor" <<'PY'
import json, re, sys
data = json.loads(sys.argv[1])
rows = []
for item in data["projects"]:
    raw = item.get("name") or item["id"]
    cleaned = re.sub(r"[\\/\n\r\t]+", " ", raw).strip().replace("..", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .") or f"project-{item['id']}"
    rows.append(f"{item['id']}:/projects/{cleaned[:120]}")
print("\n".join(sorted(rows)))
PY
}

local_container_reusable() {
  local name="$1"
  local port="$2"
  local password="$3"
  local dest="$4"
  local descriptor="$5"
  local stamp current desired container_image current_image
  [[ "$LOCAL_MODE" == "1" ]] || return 1
  docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null | grep -qx true || return 1
  docker port "$name" "${CONTAINER_PORT}/tcp" 2>/dev/null | grep -qx "127.0.0.1:${port}" || return 1
  container_image="$(docker inspect -f '{{.Image}}' "$name" 2>/dev/null || true)"
  current_image="$(docker image inspect -f '{{.Id}}' "${IMAGE_NAME}:${IMAGE_TAG}" 2>/dev/null || true)"
  [[ -n "$container_image" && -n "$current_image" && "$container_image" == "$current_image" ]] || return 1
  curl -fsS --max-time 2 -u "opencode:${password}" "http://127.0.0.1:${port}/api/info" >/dev/null 2>&1 || return 1
  stamp=""
  if [[ -f "$dest/.config.sha256" ]]; then
    stamp="$(tr -d '[:space:]' < "$dest/.config.sha256")"
  fi
  current="$(config_digest "$dest")"
  [[ -n "$current" && "$current" == "$stamp" ]] || return 1
  desired="$(project_binds "$descriptor")"
  python3 - "$name" "$desired" <<'PY'
import json, subprocess, sys
name, desired = sys.argv[1], sys.argv[2]
info = json.loads(subprocess.check_output(["docker", "inspect", name], text=True))[0]
found = []
for mount in info.get("Mounts") or []:
    dest = str(mount.get("Destination") or "")
    if dest.startswith("/projects/"):
        source = str(mount.get("Source") or "")
        project_id = source.rstrip("/").rsplit("/", 1)[-1]
        found.append(f"{project_id}:{dest}")
raise SystemExit(0 if "\n".join(sorted(found)) == desired else 1)
PY
}

start_container() {
  local user_id="$1"
  local slot="$2"
  local descriptor="$3"
  local name port dest password
  name="$(container_name "$user_id")"
  port="$(host_port "$slot")"
  dest="$(user_dir "$user_id")"
  password="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["opencode_password"])' "$descriptor")"

  local -a mounts=()
  while IFS=$'\t' read -r project_id bind_name; do
    [[ -n "$project_id" ]] || continue
    # Personal consoles never bind a project read-write. Writes go through MCP.
    mounts+=(-v "$ROOT_DIR/project-mounts-ro/${project_id}:/projects/${bind_name}:ro")
  done < <(python3 - "$descriptor" <<'PY'
import json, re, sys
data = json.loads(sys.argv[1])
for item in data["projects"]:
    raw = item.get("name") or item["id"]
    cleaned = re.sub(r"[\\/\n\r\t]+", " ", raw).strip().replace("..", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .") or f"project-{item['id']}"
    print(f"{item['id']}\t{cleaned[:120]}")
PY
)

  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'DRY_RUN=1\n'
    printf 'CONTAINER=%s\n' "$name"
    printf 'HOST_PORT=%s\n' "$port"
    printf 'NETWORK=%s\n' "$NETWORK_NAME"
    printf 'PUBLISH_NETWORK=%s\n' "$PUBLISH_NETWORK"
    printf 'IMAGE=%s:%s\n' "$IMAGE_NAME" "$IMAGE_TAG"
    python3 - "$descriptor" <<'PY'
import json, sys
data = json.loads(sys.argv[1])
print("INTERNET=%s" % ("on" if data.get("internet_enabled") else "off"))
PY
    python3 - "$descriptor" <<'PY'
import json, re, sys
data = json.loads(sys.argv[1])
for item in data["projects"]:
    raw = item.get("name") or item["id"]
    cleaned = re.sub(r"[\\/\n\r\t]+", " ", raw).strip().replace("..", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .") or f"project-{item['id']}"
    print(f"BIND={item['id']}:/projects/{cleaned[:120]}")
PY
    return 0
  fi

  require_console_networks

  if local_container_reusable "$name" "$port" "$password" "$dest" "$descriptor"; then
    wait_healthy "$port" "$password"
    wait_for_model "$port" "$password"
    apply_user_internet "$user_id"
    return 0
  fi

  if docker inspect "$name" >/dev/null 2>&1; then
    clear_user_internet "$user_id"
    docker rm -f "$name" >/dev/null
  fi

  # Create on the publish network so Docker can bind 127.0.0.1.
  # opencode-llm stays internal, and that internal-only attach drops -p.
  docker run -d \
    --name "$name" \
    --network "$PUBLISH_NETWORK" \
    --add-host "cloud.imcmontanai.ru:host-gateway" \
    --restart unless-stopped \
    --memory 2g \
    --memory-swap 2g \
    --cpus 2.0 \
    --pids-limit 256 \
    --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --read-only \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m \
    --user "$CONTAINER_USER" \
    -p "127.0.0.1:${port}:${CONTAINER_PORT}" \
    --env-file "$dest/runtime.env" \
    -e HOME=/home/opencode \
    -e TMPDIR=/home/opencode/.cache \
    -v "$dest/local:/home/opencode/.local" \
    -v "$dest/data:/home/opencode/.local/share/opencode" \
    -v "$dest/config:/home/opencode/.config/opencode" \
    -v "$dest/cache:/home/opencode/.cache" \
    -v "$dest/drafts:/workspace/drafts" \
    -v "$dest/live-context:/home/opencode/live-context" \
    -v "$ROOT_DIR/skills:/opt/imc/skills:ro" \
    ${mounts[@]+"${mounts[@]}"} \
    "${IMAGE_NAME}:${IMAGE_TAG}" \
    serve --hostname 0.0.0.0 --port "$CONTAINER_PORT" >/dev/null

  docker network connect "$NETWORK_NAME" "$name" \
    || fail "failed to attach $name to $NETWORK_NAME"
  docker port "$name" "${CONTAINER_PORT}/tcp" | grep -qx "127.0.0.1:${port}" \
    || fail "OpenCode port 127.0.0.1:${port} is not published"

  wait_healthy "$port" "$password"
  if [[ "$LOCAL_MODE" == "1" ]]; then
    wait_for_model "$port" "$password"
    config_digest "$dest" > "$dest/.config.sha256"
  fi
  apply_user_internet "$user_id"
}

valid_internet_flag() {
  [[ "${1:-}" == "on" || "${1:-}" == "off" ]] || fail "internet flag must be on or off"
}

console_publish_ip() {
  local name="$1"
  docker inspect -f "{{(index .NetworkSettings.Networks \"$PUBLISH_NETWORK\").IPAddress}}" "$name" 2>/dev/null || true
}

apply_user_internet() {
  local user_id="$1"
  local dest flag
  dest="$(user_dir "$user_id")"
  flag="$(load_runtime_value "$dest/runtime.env" OPENCODE_INTERNET)"
  if [[ "$DRY_RUN" == "1" || "$LOCAL_MODE" == "1" ]]; then
    printf 'INTERNET=%s\n' "$([[ "$flag" == "1" ]] && echo on || echo off)"
    return 0
  fi
  if [[ "$flag" == "1" ]]; then
    bash "$SCRIPT_DIR/opencode-publish-firewall.sh" apply-user "$user_id" on
  else
    bash "$SCRIPT_DIR/opencode-publish-firewall.sh" apply-user "$user_id" off
  fi
}

clear_user_internet() {
  local user_id="$1"
  if [[ "$DRY_RUN" == "1" || "$LOCAL_MODE" == "1" ]]; then
    return 0
  fi
  # Drop source-IP allow/SNAT rules before Docker can reuse the address.
  bash "$SCRIPT_DIR/opencode-publish-firewall.sh" apply-user "$user_id" off
}

cmd_set_internet() {
  [[ $# -eq 2 ]] || usage
  valid_user_id "$1"
  valid_internet_flag "$2"
  require_root_unless_dry
  local dest current
  dest="$(user_dir "$1")"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'SET_INTERNET=%s:%s\n' "$1" "$2"
    return 0
  fi
  [[ -f "$dest/runtime.env" ]] || return 0
  current="$(load_runtime_value "$dest/runtime.env" OPENCODE_INTERNET)"
  if [[ "$2" == "on" && "$current" != "1" ]] || [[ "$2" == "off" && "$current" == "1" ]]; then
    python3 - "$dest/runtime.env" "$2" <<'PY'
import os, stat, sys, tempfile
from pathlib import Path
path = Path(sys.argv[1])
wanted = "1" if sys.argv[2] == "on" else "0"
info = os.lstat(path)
if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
    raise SystemExit("refusing non-regular runtime.env")
lines = []
seen = False
for raw in path.read_text(encoding="utf-8").splitlines():
    if raw.startswith("OPENCODE_INTERNET="):
        lines.append(f"OPENCODE_INTERNET={wanted}")
        seen = True
    else:
        lines.append(raw)
if not seen:
    lines.append(f"OPENCODE_INTERNET={wanted}")
fd, tmp_name = tempfile.mkstemp(prefix=".opencode-", dir=path.parent)
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    handle.write("\n".join(lines) + "\n")
    handle.flush()
    os.fsync(handle.fileno())
os.chmod(tmp_name, 0o600, follow_symlinks=False)
os.replace(tmp_name, path)
PY
  fi
  apply_user_internet "$1"
}

cmd_ensure() {
  [[ $# -eq 2 ]] || usage
  valid_user_id "$1"
  valid_slot "$2"
  require_root_unless_dry
  local descriptor owner
  descriptor="$(read_descriptor)"
  owner="$(slot_owner "$2" "$1" || true)"
  [[ -z "$owner" ]] || fail "slot $2 is already used by user $owner"
  if [[ "$DRY_RUN" != "1" ]]; then
    mkdir -p "$ROOT_DIR/users" "$ROOT_DIR/project-mounts-ro" "$ROOT_DIR/skills"
    chmod 711 "$ROOT_DIR/project-mounts-ro" || true
  fi
  ensure_mounts "$descriptor"
  if [[ "$DRY_RUN" != "1" ]]; then
    write_user_files "$1" "$2" "$descriptor"
  fi
  start_container "$1" "$2" "$descriptor"
}

cmd_touch() {
  [[ $# -eq 1 ]] || usage
  valid_user_id "$1"
  require_root_unless_dry
  local dest
  dest="$(user_dir "$1")"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'TOUCH=%s\n' "$dest/last_active"
    return 0
  fi
  [[ -f "$FILES_PY" ]] || fail "write-user-files.py is missing"
  python3 "$FILES_PY" touch "$dest"
}

cmd_stop() {
  [[ $# -eq 1 ]] || usage
  valid_user_id "$1"
  require_root_unless_dry
  local name
  name="$(container_name "$1")"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'STOP=%s\n' "$name"
    return 0
  fi
  clear_user_internet "$1"
  if docker inspect "$name" >/dev/null 2>&1; then
    docker rm -f "$name" >/dev/null
  fi
}

cmd_status() {
  [[ $# -eq 1 ]] || usage
  valid_user_id "$1"
  require_root_unless_dry
  local name
  name="$(container_name "$1")"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '{"state":"stopped","mem_mb":0,"uptime_sec":0,"current":false}\n'
    return 0
  fi
  python3 - "$name" "${IMAGE_NAME}:${IMAGE_TAG}" <<'PY'
import json, subprocess, sys, time
name = sys.argv[1]
image_ref = sys.argv[2]
try:
    raw = subprocess.check_output(
        ["docker", "inspect", name],
        stderr=subprocess.DEVNULL,
        text=True,
    )
except subprocess.CalledProcessError:
    print(json.dumps({"state": "stopped", "mem_mb": 0, "uptime_sec": 0, "current": False}))
    raise SystemExit(0)
info = json.loads(raw)[0]
running = bool(info.get("State", {}).get("Running"))
container_image = str(info.get("Image") or "")
current_image = ""
try:
    current_image = subprocess.check_output(
        ["docker", "image", "inspect", "-f", "{{.Id}}", image_ref],
        stderr=subprocess.DEVNULL,
        text=True,
    ).strip()
except subprocess.CalledProcessError:
    current_image = ""
current = bool(running and container_image and current_image and container_image == current_image)
started = info.get("State", {}).get("StartedAt") or ""
uptime = 0
if running and started:
    # docker StartedAt is RFC3339; a failed parse stays 0.
    try:
        from datetime import datetime, timezone
        started_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
        uptime = max(0, int(time.time() - started_dt.timestamp()))
    except Exception:
        uptime = 0
mem_mb = 0
if running:
    try:
        stats = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", name],
            stderr=subprocess.DEVNULL,
            text=True,
        ).split("/", 1)[0].strip()
        number = "".join(ch for ch in stats if ch.isdigit() or ch == ".")
        unit = "".join(ch for ch in stats if ch.isalpha()).lower()
        value = float(number or 0)
        if unit.startswith("gi"):
            mem_mb = int(value * 1024)
        elif unit.startswith("ki"):
            mem_mb = int(value / 1024)
        else:
            mem_mb = int(value)
    except Exception:
        mem_mb = 0
print(json.dumps({
    "state": "running" if running else "stopped",
    "mem_mb": mem_mb,
    "uptime_sec": uptime,
    "current": current,
}))
PY
}

cmd_sync_mounts() {
  [[ $# -eq 1 ]] || usage
  valid_user_id "$1"
  require_root_unless_dry
  local descriptor dest slot
  descriptor="$(read_descriptor)"
  dest="$(user_dir "$1")"
  slot="$(load_runtime_value "$dest/runtime.env" OPENCODE_SLOT)"
  if [[ -z "$slot" ]]; then
    fail "user $1 has no slot yet; call ensure first"
  fi
  valid_slot "$slot"
  ensure_mounts "$descriptor"
  if [[ "$DRY_RUN" != "1" ]]; then
    # Keep the existing password and key if the new descriptor omits them.
    if ! python3 -c 'import json,sys; d=json.loads(sys.argv[1]); raise SystemExit(0 if d.get("opencode_password") and d.get("litellm_virtual_key") else 1)' "$descriptor"; then
      descriptor="$(python3 - "$descriptor" "$dest/runtime.env" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(sys.argv[1])
values = {}
path = Path(sys.argv[2])
if path.is_file():
    for raw in path.read_text(encoding="utf-8").splitlines():
        if "=" in raw and not raw.strip().startswith("#"):
            name, value = raw.split("=", 1)
            values[name.strip()] = value
data["opencode_password"] = data.get("opencode_password") or values.get("OPENCODE_PASSWORD", "")
data["litellm_virtual_key"] = data.get("litellm_virtual_key") or values.get("LITELLM_VIRTUAL_KEY", "")
print(json.dumps(data, ensure_ascii=False))
PY
)"
    fi
    write_user_files "$1" "$slot" "$descriptor"
  fi
  start_container "$1" "$slot" "$descriptor"
}

session_busy() {
  local user_id="$1"
  local dest port password payload
  dest="$(user_dir "$user_id")"
  port="$(host_port "$(load_runtime_value "$dest/runtime.env" OPENCODE_SLOT)")"
  password="$(load_runtime_value "$dest/runtime.env" OPENCODE_PASSWORD)"
  [[ -n "$password" ]] || return 1
  payload="$(curl -fsS --max-time 3 -u "opencode:${password}" "http://127.0.0.1:${port}/api/session/active" || true)"
  python3 - "$payload" <<'PY'
import json, sys
raw = sys.argv[1].strip()
if not raw:
    raise SystemExit(1)
try:
    body = json.loads(raw)
except json.JSONDecodeError:
    raise SystemExit(1)
data = body.get("data") if isinstance(body, dict) else None
raise SystemExit(0 if isinstance(data, dict) and data else 1)
PY
}

cmd_list_drafts() {
  [[ $# -eq 1 ]] || usage
  valid_user_id "$1"
  require_root_unless_dry
  local drafts
  drafts="$(user_dir "$1")/drafts"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '[]\n'
    return 0
  fi
  python3 - "$drafts" <<'PY'
import json, os, stat, sys
root = sys.argv[1]
names = []
try:
    info = os.lstat(root)
except FileNotFoundError:
    info = None
if info is not None and stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
    for name in sorted(os.listdir(root)):
        if name in {".", ".."} or "/" in name:
            continue
        path = os.path.join(root, name)
        try:
            item = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(item.st_mode):
            names.append(name)
print(json.dumps(names, ensure_ascii=False))
PY
}

cmd_read_draft() {
  [[ $# -eq 2 ]] || usage
  valid_user_id "$1"
  valid_draft_name "$2"
  require_root_unless_dry
  local drafts
  drafts="$(user_dir "$1")/drafts"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'READ_DRAFT=%s\n' "$drafts/$2"
    return 0
  fi
  [[ -f "$DRAFT_PY" ]] || fail "read-draft.py is missing"
  python3 "$DRAFT_PY" "$drafts" "$2"
}

cmd_write_live_context() {
  [[ $# -eq 2 ]] || usage
  valid_user_id "$1"
  valid_file_key "$2"
  require_root_unless_dry
  local live
  live="$(user_dir "$1")/live-context"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf 'WRITE_LIVE_CONTEXT=%s\n' "$live/$2.md"
    return 0
  fi
  [[ -f "$LIVE_PY" ]] || fail "write-live-context.py is missing"
  python3 "$LIVE_PY" "$live" "$2"
}

cmd_reap_idle() {
  local max_idle="${1:-2700}"
  [[ $# -le 1 ]] || usage
  valid_idle "$max_idle"
  require_root_unless_dry
  local now dest user_id last
  now="$(date +%s)"
  shopt -s nullglob
  for dest in "$ROOT_DIR"/users/u-*; do
    user_id="${dest##*/u-}"
    [[ "$user_id" =~ ^[1-9][0-9]*$ ]] || continue
    last=0
    if [[ -f "$FILES_PY" ]]; then
      last="$(python3 "$FILES_PY" read-last-active "$dest/last_active" || true)"
    fi
    [[ "$last" =~ ^[0-9]+$ ]] || last=0
    if (( now - last <= max_idle )); then
      continue
    fi
    if [[ "$DRY_RUN" == "1" ]]; then
      printf 'REAP=%s\n' "$user_id"
      continue
    fi
    if container_running "$(container_name "$user_id")" && session_busy "$user_id"; then
      continue
    fi
    cmd_stop "$user_id"
  done
}

[[ $# -ge 1 ]] || usage
command_name="$1"
shift
case "$command_name" in
  ensure) cmd_ensure "$@" ;;
  touch) cmd_touch "$@" ;;
  stop) cmd_stop "$@" ;;
  status) cmd_status "$@" ;;
  sync-mounts) cmd_sync_mounts "$@" ;;
  reap-idle) cmd_reap_idle "$@" ;;
  list-drafts) cmd_list_drafts "$@" ;;
  read-draft) cmd_read_draft "$@" ;;
  write-live-context) cmd_write_live_context "$@" ;;
  set-internet) cmd_set_internet "$@" ;;
  *) usage ;;
esac
