#!/usr/bin/env bash
# Copy every OnlyOffice plugin from the repo into the running Document Server.
# The image's sdkjs-plugins directory is not mounted over: a new image keeps
# its own plugins, and this script adds ours on top.
# Extra fonts from /opt/onlyoffice/fonts are copied in only when the container
# does not already have them, then the font index is rebuilt.
set -euo pipefail

REPO_DIR="${1:-}"
if [[ -z "$REPO_DIR" || ! -d "$REPO_DIR/onlyoffice" ]]; then
  echo "usage: install-plugins.sh REPO_DIR" >&2
  exit 2
fi

CONTAINER="${ONLYOFFICE_CONTAINER:-onlyoffice-documentserver-1}"
PORT="${ONLYOFFICE_PORT:-8088}"
FONT_HOST="/opt/onlyoffice/fonts"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is not installed — skip OnlyOffice plugins"
  exit 0
fi
if ! docker ps -a --format '{{.Names}}' | grep -qx "$CONTAINER"; then
  echo "container $CONTAINER is absent — skip OnlyOffice plugins"
  exit 0
fi

install_one() {
  local src="$1"
  local guid host_dir remote
  guid="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["guid"])' "$src/config.json")"
  host_dir="/opt/onlyoffice/plugins/$guid"
  remote="/var/www/onlyoffice/documentserver/sdkjs-plugins/$guid"
  mkdir -p "$host_dir"
  if [[ "$(readlink -f "$src")" != "$(readlink -f "$host_dir")" ]]; then
    cp -R "$src/." "$host_dir/"
  fi
  docker exec "$CONTAINER" mkdir -p "$remote"
  docker cp "$host_dir/." "$CONTAINER:$remote/"
  docker exec "$CONTAINER" bash -lc "cd '$remote' && \
    gzip -c -n config.json > config.json.gz && \
    gzip -c -n index.html > index.html.gz && \
    if [ -d scripts ]; then \
      for js in scripts/*.js; do \
        [ -f \"\$js\" ] || continue; \
        gzip -c -n \"\$js\" > \"\$js.gz\"; \
      done; \
    fi && \
    chmod -R a+rX ."
  curl --globoff --fail --silent --show-error \
    "http://127.0.0.1:${PORT}/sdkjs-plugins/${guid}/config.json" >/dev/null
  echo "OnlyOffice plugin $guid is served"
}

# The Project panel JS changed, so the previous GUID must leave the host and
# the Document Server. A leftover host copy must not be treated as an extra
# plugin: otherwise this script reinstalls it and the removal below never runs.
OLD_PROJECT_GUID='asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}'
OLDER_PROJECT_GUID='asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}'
OLDEST_PROJECT_GUID='asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}'
LEGACY_PROJECT_GUID='asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}'
ANCIENT_PROJECT_GUID='asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}'

shopt -s nullglob
installed=0
installed_guids=" "
for src in "$REPO_DIR"/onlyoffice/*/; do
  if [[ -f "$src/config.json" ]]; then
    install_one "$src"
    installed=1
    installed_guids="$installed_guids $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["guid"])' "$src/config.json") "
  fi
done
PLUGIN_HOST="/opt/onlyoffice/plugins"
if [[ -d "$PLUGIN_HOST" ]]; then
  for src in "$PLUGIN_HOST"/*/; do
    if [[ ! -f "$src/config.json" ]]; then
      continue
    fi
    guid="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["guid"])' "$src/config.json")"
    if [[ "$guid" == "$OLD_PROJECT_GUID" || "$(basename "$src")" == "$OLD_PROJECT_GUID" ]]; then
      continue
    fi
    if [[ "$guid" == "$OLDER_PROJECT_GUID" || "$(basename "$src")" == "$OLDER_PROJECT_GUID" ]]; then
      continue
    fi
    if [[ "$guid" == "$OLDEST_PROJECT_GUID" || "$(basename "$src")" == "$OLDEST_PROJECT_GUID" ]]; then
      continue
    fi
    if [[ "$guid" == "$LEGACY_PROJECT_GUID" || "$(basename "$src")" == "$LEGACY_PROJECT_GUID" ]]; then
      continue
    fi
    if [[ "$guid" == "$ANCIENT_PROJECT_GUID" || "$(basename "$src")" == "$ANCIENT_PROJECT_GUID" ]]; then
      continue
    fi
    if [[ "$installed_guids" == *" $guid "* ]]; then
      continue
    fi
    install_one "$src"
    installed=1
    installed_guids="$installed_guids $guid "
  done
fi
if [[ "$installed" -ne 1 ]]; then
  echo "no OnlyOffice plugins found under $REPO_DIR/onlyoffice" >&2
  exit 1
fi

rm -rf "/opt/onlyoffice/plugins/$OLD_PROJECT_GUID" "/opt/onlyoffice/plugins/$OLDER_PROJECT_GUID" "/opt/onlyoffice/plugins/$OLDEST_PROJECT_GUID" "/opt/onlyoffice/plugins/$LEGACY_PROJECT_GUID" "/opt/onlyoffice/plugins/$ANCIENT_PROJECT_GUID"
docker exec "$CONTAINER" rm -rf "/var/www/onlyoffice/documentserver/sdkjs-plugins/$OLD_PROJECT_GUID" || true
docker exec "$CONTAINER" rm -rf "/var/www/onlyoffice/documentserver/sdkjs-plugins/$OLDER_PROJECT_GUID" || true
docker exec "$CONTAINER" rm -rf "/var/www/onlyoffice/documentserver/sdkjs-plugins/$OLDEST_PROJECT_GUID" || true
docker exec "$CONTAINER" rm -rf "/var/www/onlyoffice/documentserver/sdkjs-plugins/$LEGACY_PROJECT_GUID" || true
docker exec "$CONTAINER" rm -rf "/var/www/onlyoffice/documentserver/sdkjs-plugins/$ANCIENT_PROJECT_GUID" || true
echo "Removed previous OnlyOffice Project panel $OLD_PROJECT_GUID"

# The community image does not ship the AI tab. The plugin is staged on the host,
# and the editor shows the tab only when this guid is in autostart.
AI_GUID='asc.{9DC93CDB-B576-4F0C-B55E-FCC9C48DD007}'
IMC_GUID='asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}'
ai_autostart="$(docker exec -i "$CONTAINER" python3 - "$AI_GUID" "$IMC_GUID" "$OLD_PROJECT_GUID" "$OLDER_PROJECT_GUID" "$OLDEST_PROJECT_GUID" "$LEGACY_PROJECT_GUID" "$ANCIENT_PROJECT_GUID" <<'PY'
import json
import sys
from pathlib import Path

path = Path("/etc/onlyoffice/documentserver/local.json")
data = json.loads(path.read_text())
coauthoring = data.setdefault("services", {}).setdefault("CoAuthoring", {})
plugins = coauthoring.setdefault("plugins", {})
current = list(plugins.get("autostart") or [])
keep = sys.argv[1:3]
drop = set(sys.argv[3:])
changed = False
next_autostart = []
for guid in current:
    if guid in drop:
        changed = True
        continue
    next_autostart.append(guid)
for guid in keep:
    if guid in next_autostart:
        continue
    next_autostart.append(guid)
    changed = True
plugins["autostart"] = next_autostart
plugins.setdefault("uri", "/sdkjs-plugins")
if changed:
    path.write_text(json.dumps(data, indent=2) + "\n")
print("added" if changed else "present")
PY
)"
echo "OnlyOffice AI plugin autostart: ${ai_autostart}"
if [[ "$ai_autostart" == "added" ]]; then
  docker exec "$CONTAINER" supervisorctl restart ds:docservice
fi

panel_state="$(docker exec -i "$CONTAINER" python3 - < "$REPO_DIR/deploy/onlyoffice/keep_panel_closed.py")"
echo "IMC AI panel stays closed: ${panel_state}"
if [[ "$panel_state" == "reload" ]]; then
  docker exec "$CONTAINER" nginx -s reload
fi

# The editor service worker caches sdkjs-plugins for the life of the build
# hash and then serves that copy instead of the files on disk. A plugin update
# never reaches an already opened editor. Leave the other static assets cached.
docker exec -i "$CONTAINER" python3 - <<'PY'
import gzip
import io
import os
from pathlib import Path

path = Path("/var/www/onlyoffice/documentserver/sdkjs/common/serviceworker/document_editor_service_worker.js")
if not path.is_file():
    print("OnlyOffice service worker is absent")
    raise SystemExit(0)
text = path.read_text(encoding="utf-8")
needle = '"sdkjs-plugins/",'
if needle not in text:
    print("OnlyOffice service worker already skips the plugin cache")
    raise SystemExit(0)
os.chmod(path.parent, 0o755)
os.chmod(path, 0o644)
updated = text.replace(needle, "", 1)
path.write_text(updated, encoding="utf-8")
gz = path.with_name(path.name + ".gz")
if gz.exists():
    os.chmod(gz, 0o644)
buf = io.BytesIO()
with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as archive:
    archive.write(updated.encode("utf-8"))
gz.write_bytes(buf.getvalue())
os.chmod(path, 0o644)
os.chmod(gz, 0o644)
print("OnlyOffice service worker no longer caches plugins")
PY

font_in_container() {
  local base="$1"
  local dir="$2"
  docker exec "$CONTAINER" test -f "/usr/share/fonts/truetype/$dir/$base"
}

# Fonts already in the image are indexed by that image. Fonts we copy into
# custom/ are recorded only after documentserver-generate-allfonts.sh succeeds,
# so a failed indexing run is retried.
FONT_INDEX="/var/www/onlyoffice/Data/extra-fonts.indexed"
font_count=0
need_copy=0
pending=()
if [[ -d "$FONT_HOST" ]]; then
  for font in "$FONT_HOST"/*; do
    [[ -f "$font" ]] || continue
    case "$font" in
      *.ttf|*.TTF|*.otf|*.OTF|*.ttc|*.TTC) ;;
      *) continue ;;
    esac
    font_count=$((font_count + 1))
    base="$(basename "$font")"
    if font_in_container "$base" msttcorefonts; then
      continue
    fi
    pending+=("$base")
    if ! font_in_container "$base" custom; then
      need_copy=1
    fi
  done
fi
if [[ "$font_count" -eq 0 ]]; then
  echo "OnlyOffice extra fonts are not staged in $FONT_HOST"
elif [[ "${#pending[@]}" -eq 0 ]]; then
  echo "OnlyOffice extra fonts already present"
else
  if [[ "$need_copy" -eq 1 ]]; then
    echo "Copying extra fonts into $CONTAINER"
    docker exec "$CONTAINER" mkdir -p /usr/share/fonts/truetype/custom
    docker cp "$FONT_HOST/." "$CONTAINER:/usr/share/fonts/truetype/custom/"
    docker exec "$CONTAINER" chmod -R a+rX /usr/share/fonts/truetype/custom
  fi
  expected="$(printf '%s\n' "${pending[@]}" | sort)"
  current="$(docker exec "$CONTAINER" cat "$FONT_INDEX" 2>/dev/null || true)"
  if [[ "$current" == "$expected" ]]; then
    echo "OnlyOffice extra fonts already indexed"
  else
    echo "Indexing extra fonts in $CONTAINER"
    docker exec "$CONTAINER" /usr/bin/documentserver-generate-allfonts.sh
    printf '%s\n' "$expected" | docker exec -i "$CONTAINER" tee "$FONT_INDEX" >/dev/null
    echo "OnlyOffice extra fonts indexed"
  fi
fi
