#!/usr/bin/env bash
# Mount one Nextcloud project folder over WebDAV and expose only that tree
# to the DSH container at /mnt/dsh-projects/<token>.
#
# The parent directory is mode 0711 and <token> is unguessable, so a session
# whose cwd is this mount cannot list sibling projects. The davfs mount is
# private to this directory; the shared /workspace volume is not this cwd.
#
# davfs2 1.7.0 percent-encodes the path itself and has no secrets= mount
# option. Leave the path raw (spaces and non-ASCII included) and pass the
# app password on stdin with -o username=. The WebDAV username is visible to
# ps for the mount; the token is not.
#
# Django starts this script from ai_app.service. That unit uses
# KillMode=control-group, so a leftover mount.davfs in the service cgroup is
# SIGKILLed on restart and the FUSE mount stays disconnected. Start davfs in
# a transient system.slice scope so the daemon leaves the ai_app cgroup.
#
# Usage: mount-project-webdav.sh mount <32-hex-token> <disk-path> [env-file]
#        mount-project-webdav.sh print-url <32-hex-token> <disk-path> [env-file]
set -euo pipefail

log() { printf '%s\n' "$*" >&2; }
fail() { log "$*"; exit 1; }

action="${1:-}"
token="${2:-}"
disk_path="${3:-}"
env_file="${4:-}"
dry_run=0
if [[ "$action" == "print-url" ]]; then
  dry_run=1
fi

if [[ "$dry_run" -eq 0 && "$(id -u)" -ne 0 ]]; then
  fail "mount-project-webdav.sh must run as root"
fi

[[ "$action" == "mount" || "$action" == "print-url" ]] || fail "usage: mount-project-webdav.sh mount|print-url <token> <disk-path> [env-file]"
[[ "$token" =~ ^[a-f0-9]{32}$ ]] || fail "mount token must be 32 hex characters"
[[ "$disk_path" == /* && "$disk_path" != *".."* ]] || fail "disk path must be absolute and stay inside one tree"

if [[ -n "$env_file" ]]; then
  [[ -f "$env_file" ]] || fail "env file is missing"
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
  token="${2:-}"
  disk_path="${3:-}"
fi

base="${NEXTCLOUD_INTERNAL_BASE_URL:-${NEXTCLOUD_PROVISIONING_BASE_URL:-${NEXTCLOUD_BASE_URL:-}}}"
base="${base%/}"
user_name="${NEXTCLOUD_PROVISIONING_USERNAME:-}"
password="${NEXTCLOUD_PROVISIONING_TOKEN:-}"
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

host_root="${DSH_PROJECT_MOUNTS_HOST:-/opt/dsh/project-mounts}"
container_root="${DSH_PROJECT_MOUNTS_CONTAINER:-/mnt/dsh-projects}"
dest="$host_root/$token"
# davfs encodes this path once. A pre-encoded % would be sent as %25.
webdav_url="$base/remote.php/dav/files/$user_name/${disk_path#/}"

# Django loads prod.env. The container user lives in dsh.env as DSH_UID/DSH_GID.
# Prefer values already present after the passed env file, then fill only those
# two keys from dsh.env. Do not default to 1000: production node is 1001.
dsh_env_file="${DSH_ENV_FILE:-/opt/dsh/dsh.env}"

read_dsh_env_key() {
  local key="$1"
  local file="$2"
  local line value
  [[ -f "$file" ]] || return 0
  line="$(grep -E "^${key}=" "$file" | tail -n 1 || true)"
  value="${line#*=}"
  value="${value%\"}"
  value="${value#\"}"
  value="${value%\'}"
  value="${value#\'}"
  printf '%s\n' "$value"
}

if [[ -z "${DSH_UID:-}" ]]; then
  DSH_UID="$(read_dsh_env_key DSH_UID "$dsh_env_file")"
fi
if [[ -z "${DSH_GID:-}" ]]; then
  DSH_GID="$(read_dsh_env_key DSH_GID "$dsh_env_file")"
fi

if [[ "$dry_run" -eq 1 ]]; then
  printf 'WEBDAV_URL=%s\n' "$webdav_url"
  printf 'MOUNT_AUTH=username-stdin\n'
  exit 0
fi

[[ "${DSH_UID:-}" =~ ^[1-9][0-9]*$ ]] || fail "DSH_UID is missing or invalid"
[[ "${DSH_GID:-}" =~ ^[1-9][0-9]*$ ]] || fail "DSH_GID is missing or invalid"

mkdir -p "$host_root" "$dest"
chmod 711 "$host_root"
if ! mountpoint -q "$host_root"; then
  mount --bind "$host_root" "$host_root"
fi
mount --make-rshared "$host_root" 2>/dev/null || mount --make-shared "$host_root"

if mountpoint -q "$dest"; then
  printf 'CONTAINER_CWD=%s/%s\n' "$container_root" "$token"
  exit 0
fi

command -v mount.davfs >/dev/null || fail "mount.davfs is not installed"
command -v systemd-run >/dev/null || fail "systemd-run is not installed"

conf_file="$(mktemp)"
chmod 600 "$conf_file"
trap 'rm -f "$conf_file"' EXIT
cat > "$conf_file" <<'EOF'
ask_auth 0
use_locks 0
EOF

# --scope keeps stdin, so the app password still reaches mount.davfs.
# The daemon stays in this scope after mount returns.
printf '%s\n' "$password" | systemd-run --scope --quiet --collect \
  --unit="dsh-davfs-${token}" \
  --slice=system.slice \
  --description="DSH WebDAV mount ${token}" \
  -- env LC_ALL=C.UTF-8 mount -t davfs "$webdav_url" "$dest" \
  -o "conf=$conf_file,username=$user_name,uid=${DSH_UID},gid=${DSH_GID},dir_mode=750,file_mode=640"
mount --make-rprivate "$dest" 2>/dev/null || true
chmod 750 "$dest" 2>/dev/null || true
printf 'CONTAINER_CWD=%s/%s\n' "$container_root" "$token"
