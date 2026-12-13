#!/usr/bin/env bash
# Kept so older deploy steps still install every plugin, not only the project panel.
exec "$(cd "$(dirname "$0")" && pwd)/install-plugins.sh" "$@"
