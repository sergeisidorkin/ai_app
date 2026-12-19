#!/usr/bin/env bash
set -euo pipefail

mkdir -p \
  "${HOME}/.config/opencode" \
  "${HOME}/.local/share/opencode" \
  "${HOME}/live-context" \
  /workspace/drafts

if [[ "${1:-}" == "serve" ]]; then
  exec opencode "$@"
fi

exec opencode "$@"
