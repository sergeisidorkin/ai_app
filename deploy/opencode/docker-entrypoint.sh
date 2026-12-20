#!/usr/bin/env bash
set -euo pipefail

mkdir -p \
  "${HOME}/.config/opencode" \
  "${HOME}/.local/share/opencode" \
  "${HOME}/live-context" \
  /workspace/drafts

if [[ "${1:-}" != "serve" ]]; then
  exec opencode "$@"
fi

listen_host="0.0.0.0"
listen_port="${OPENCODE_PORT:-4096}"
internal_port="${OPENCODE_INTERNAL_PORT:-4097}"
args=("$@")
i=1
while (( i < ${#args[@]} )); do
  case "${args[$i]}" in
    --hostname)
      listen_host="${args[$((i + 1))]:-$listen_host}"
      i=$((i + 2))
      ;;
    --hostname=*)
      listen_host="${args[$i]#--hostname=}"
      i=$((i + 1))
      ;;
    --port)
      listen_port="${args[$((i + 1))]:-$listen_port}"
      i=$((i + 2))
      ;;
    --port=*)
      listen_port="${args[$i]#--port=}"
      i=$((i + 1))
      ;;
    *)
      i=$((i + 1))
      ;;
  esac
done

opencode serve --hostname 127.0.0.1 --port "$internal_port" &
opencode_pid=$!
python3 /usr/local/bin/opencode-brand-proxy \
  --listen-host "$listen_host" \
  --listen-port "$listen_port" \
  --upstream-host 127.0.0.1 \
  --upstream-port "$internal_port" \
  --branding-dir /usr/local/share/opencode-brand &
proxy_pid=$!

cleanup() {
  kill "$proxy_pid" "$opencode_pid" 2>/dev/null || true
}
trap cleanup EXIT

status=0
wait -n "$opencode_pid" "$proxy_pid" || status=$?
exit "$status"
