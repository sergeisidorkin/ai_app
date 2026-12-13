#!/usr/bin/env bash
# Mount one Nextcloud project folder over WebDAV and expose only that tree
# to the DSH container at /mnt/dsh-projects/<token>.
#
# The parent directory is mode 0711 and <token> is unguessable, so a session
# whose cwd is this mount cannot list sibling projects. The davfs mount is
# private to this directory; the shared /workspace volume is not this cwd.
#
# Usage: mount-project-webdav.sh mount <32-hex-token> <disk-path> [env-file]
set -euo pipefail

log() { printf '%s\n' "$*" >&2; }
fail() { log "$*"; exit 1; }

if [[ "$(id -u)" -ne 0 ]]; then
  fail "mount-project-webdav.sh must run as root"
fi

action="${1:-}"
token="${2:-}"
disk_path="${3:-}"
env_file="${4:-}"

[[ "$action" == "mount" ]] || fail "usage: mount-project-webdav.sh mount <token> <disk-path> [env-file]"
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

host_root="${DSH_PROJECT_MOUNTS_HOST:-/opt/dsh/project-mounts}"
container_root="${DSH_PROJECT_MOUNTS_CONTAINER:-/mnt/dsh-projects}"
dest="$host_root/$token"
encoded_path="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1].lstrip("/"), safe="/"))' "$disk_path")"
encoded_user="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$user_name")"
webdav_url="$base/remote.php/dav/files/$encoded_user/$encoded_path"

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

secret_file="$(mktemp)"
conf_file="$(mktemp)"
chmod 600 "$secret_file" "$conf_file"
trap 'rm -f "$secret_file" "$conf_file"' EXIT
printf '%s "%s" "%s"\n' "$webdav_url" "$user_name" "$password" > "$secret_file"
cat > "$conf_file" <<'EOF'
ask_auth 0
use_locks 0
EOF

mount -t davfs "$webdav_url" "$dest" -o "conf=$conf_file,secrets=$secret_file,uid=1000,gid=1000,dir_mode=750,file_mode=640"
mount --make-rprivate "$dest" 2>/dev/null || true
chmod 750 "$dest" 2>/dev/null || true
printf 'CONTAINER_CWD=%s/%s\n' "$container_root" "$token"
