#!/usr/bin/env bash
# Start the local Nextcloud on http://127.0.0.1:8091.
# Does not touch the production compose or prod.env.
# --write-env updates only the Nextcloud URL lines in .env.dev.
# --app-password prints an app password for the local admin account.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="$ROOT/deploy/nextcloud"
ENV_FILE="$DIR/nextcloud.local.env"
EXAMPLE="$DIR/nextcloud.local.env.example"
APP_ENV="$ROOT/.env.dev"
COMPOSE=(docker compose -f "$DIR/docker-compose.local.yml" --project-directory "$DIR")
WRITE_ENV=0
APP_PASSWORD=0

if [[ "${1:-}" == "--write-env" ]]; then
  WRITE_ENV=1
elif [[ "${1:-}" == "--app-password" ]]; then
  APP_PASSWORD=1
elif [[ -n "${1:-}" ]]; then
  echo "usage: scripts/dev_nextcloud_up.sh [--write-env | --app-password]" >&2
  exit 2
fi

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$EXAMPLE" "$ENV_FILE"
  echo "Created $ENV_FILE"
  echo "Set NEXTCLOUD_ADMIN_PASSWORD and POSTGRES_PASSWORD, then run this script again."
  exit 0
fi

if grep -q 'replace-me' "$ENV_FILE"; then
  echo "Replace the placeholder passwords in $ENV_FILE, then run again." >&2
  exit 1
fi

# Passwords stay in the env file. Compose interpolates $ only in variables
# referenced from the compose file, so those are loaded separately.
eval "$(
  python3 - "$ENV_FILE" <<'PY'
import sys
from pathlib import Path

wanted = {"ROOT", "POSTGRES_DB", "POSTGRES_USER", "NEXTCLOUD_ADMIN_USER"}
for line in Path(sys.argv[1]).read_text().splitlines():
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    if key not in wanted:
        continue
    quote = "'"
    escaped = value.replace(quote, quote + "\\'" + quote)
    print(f"export {key}={quote}{escaped}{quote}")
PY
)"

admin_user="$(
  python3 - "$ENV_FILE" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("NEXTCLOUD_ADMIN_USER="):
        print(line.split("=", 1)[1].strip())
        break
PY
)"
admin_user="${admin_user:-admin}"

if [[ "$APP_PASSWORD" -eq 1 ]]; then
  NC_PASS="$(
    python3 - "$ENV_FILE" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("NEXTCLOUD_ADMIN_PASSWORD="):
        sys.stdout.write(line.split("=", 1)[1])
        break
PY
  )"
  export NC_PASS
  if [[ -z "${NC_PASS}" ]]; then
    echo "NEXTCLOUD_ADMIN_PASSWORD is empty in $ENV_FILE" >&2
    exit 1
  fi
  container_id="$("${COMPOSE[@]}" ps -q nextcloud | head -n 1)"
  if [[ -z "$container_id" ]]; then
    echo "Local Nextcloud is not running. Start it with ./scripts/dev_nextcloud_up.sh first." >&2
    exit 1
  fi
  docker exec -e NC_PASS -u www-data "$container_id" \
    php occ user:auth-tokens:add --password-from-env --name=ai_app -n "$admin_user" --no-warnings
  unset NC_PASS
  exit 0
fi

echo "Starting local Nextcloud"
"${COMPOSE[@]}" up -d

cat <<EOF

Local Nextcloud: http://127.0.0.1:8091
Admin user: ${admin_user}

After the first start finishes, create the app password:

  ./scripts/dev_nextcloud_up.sh --app-password

Put these lines in .env.dev (the token is the value occ prints):

NEXTCLOUD_BASE_URL=http://127.0.0.1:8091
NEXTCLOUD_INTERNAL_BASE_URL=http://127.0.0.1:8091
NEXTCLOUD_PROVISIONING_BASE_URL=http://127.0.0.1:8091
NEXTCLOUD_PROVISIONING_USERNAME=${admin_user}
NEXTCLOUD_PROVISIONING_TOKEN=<app-password>

Then configure Cloud SSO and restart Django:

  ./scripts/dev_nextcloud_sso_up.sh
  ./scripts/dev_up.sh
EOF

if [[ "$WRITE_ENV" -eq 1 ]]; then
  if [[ ! -f "$APP_ENV" ]]; then
    echo ".env.dev is missing, the block above was not written." >&2
    exit 1
  fi
  python3 - "$APP_ENV" "$admin_user" <<'PY'
import sys
from pathlib import Path

path, admin = sys.argv[1], sys.argv[2]
updates = {
    "NEXTCLOUD_BASE_URL": "http://127.0.0.1:8091",
    "NEXTCLOUD_INTERNAL_BASE_URL": "http://127.0.0.1:8091",
    "NEXTCLOUD_PROVISIONING_BASE_URL": "http://127.0.0.1:8091",
    "NEXTCLOUD_PROVISIONING_USERNAME": admin,
}
text = Path(path).read_text()
lines = text.splitlines()
seen = set()
out = []
for line in lines:
    key = line.split("=", 1)[0] if "=" in line and not line.startswith("#") else None
    if key in updates:
        out.append(f"{key}={updates[key]}")
        seen.add(key)
    else:
        out.append(line)
for key, value in updates.items():
    if key not in seen:
        out.append(f"{key}={value}")
Path(path).write_text("\n".join(out) + ("\n" if text.endswith("\n") or not text else "\n"))
PY
  echo "Updated Nextcloud URLs in .env.dev. NEXTCLOUD_PROVISIONING_TOKEN was left unchanged; paste the occ app password there."
fi
