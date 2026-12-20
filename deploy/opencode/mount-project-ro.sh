#!/usr/bin/env bash
# Mount one Nextcloud project folder read-only for personal OpenCode consoles.
# One davfs process is shared by every user who may open that project.
#
# Usage:
#   mount-project-ro.sh mount <project_id> <disk-path> [env-file]
#   mount-project-ro.sh print-url <project_id> <disk-path> [env-file]
#   mount-project-ro.sh umount <project_id>
set -euo pipefail

log() { printf '%s\n' "$*" >&2; }
fail() { log "$*"; exit 1; }

action="${1:-}"
project_id="${2:-}"
disk_path="${3:-}"
env_file="${4:-}"
dry_run=0
if [[ "$action" == "print-url" ]]; then
  dry_run=1
fi

if [[ "$dry_run" -eq 0 && "${OPENCODE_MOUNT_DRY_RUN:-0}" != "1" && "$(id -u)" -ne 0 ]]; then
  fail "mount-project-ro.sh must run as root"
fi

[[ "$action" == "mount" || "$action" == "print-url" || "$action" == "umount" ]] \
  || fail "usage: mount-project-ro.sh mount|print-url|umount <project_id> [disk-path] [env-file]"
[[ "$project_id" =~ ^[1-9][0-9]*$ ]] || fail "project_id must be a positive integer"

host_root="${OPENCODE_PROJECT_MOUNTS_HOST:-/opt/opencode/project-mounts-ro}"
dest="$host_root/$project_id"

if [[ "$action" == "umount" ]]; then
  if [[ "${OPENCODE_MOUNT_DRY_RUN:-0}" == "1" ]]; then
    printf 'UMOUNT=%s\n' "$dest"
    exit 0
  fi
  if mountpoint -q "$dest"; then
    umount "$dest"
  fi
  exit 0
fi

[[ "$disk_path" == /* && "$disk_path" != *".."* && "$disk_path" != *$'\n'* ]] \
  || fail "disk path must be absolute and stay inside one tree"

if [[ -z "$env_file" ]]; then
  env_file="${OPENCODE_NEXTCLOUD_ENV_FILE:-/home/sergei/ai_appdir/env/prod.env}"
fi
if [[ -n "$env_file" && -f "$env_file" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
elif [[ "$dry_run" -eq 0 && "${OPENCODE_MOUNT_DRY_RUN:-0}" != "1" ]]; then
  fail "env file is missing"
fi

base="${NEXTCLOUD_INTERNAL_BASE_URL:-${NEXTCLOUD_PROVISIONING_BASE_URL:-${NEXTCLOUD_BASE_URL:-}}}"
base="${base%/}"
user_name="${NEXTCLOUD_PROVISIONING_USERNAME:-}"
password="${NEXTCLOUD_PROVISIONING_TOKEN:-}"
webdav_url="$base/remote.php/dav/files/$user_name/${disk_path#/}"

if [[ "$dry_run" -eq 1 || "${OPENCODE_MOUNT_DRY_RUN:-0}" == "1" ]]; then
  printf 'WEBDAV_URL=%s\n' "$webdav_url"
  printf 'MOUNT_AUTH=username-stdin\n'
  printf 'MOUNT_MODE=ro\n'
  printf 'HOST_MOUNT=%s\n' "$dest"
  exit 0
fi

[[ -n "$base" && -n "$user_name" && -n "$password" ]] || fail "Nextcloud WebDAV credentials are empty"
case "$user_name" in
  *","*|*" "*|*$'\n'*)
    fail "Nextcloud WebDAV username cannot contain a comma, space, or newline"
    ;;
esac
case "$password" in
  *$'\n'*)
    fail "Nextcloud WebDAV token cannot contain a newline"
    ;;
esac

mkdir -p "$host_root" "$dest"
chmod 711 "$host_root"
if mountpoint -q "$dest"; then
  # Personal consoles keep only a read-only davfs mount. A leftover RW mount
  # is remounted read-only; DSH mounts are a different host path and stay untouched.
  opts="$(findmnt -n -o OPTIONS --target "$dest" 2>/dev/null || true)"
  if [[ ",$opts," != *",ro,"* ]]; then
    mount -o remount,ro "$dest" || fail "personal console project mount must be read-only"
  fi
  printf 'HOST_MOUNT=%s\n' "$dest"
  exit 0
fi

command -v mount.davfs >/dev/null || fail "mount.davfs is not installed"

conf_file="$(mktemp)"
chmod 600 "$conf_file"
trap 'rm -f "$conf_file"' EXIT
cat > "$conf_file" <<'EOF'
ask_auth 0
use_locks 0
EOF

printf '%s\n' "$password" | LC_ALL=C.UTF-8 mount -t davfs "$webdav_url" "$dest" \
  -o "conf=$conf_file,username=$user_name,ro,uid=1000,gid=1000,dir_mode=550,file_mode=440"
printf 'HOST_MOUNT=%s\n' "$dest"
