# Nextcloud MCP and OnlyOffice write guard

Phase 2 file access for personal OpenCode consoles.
`/opt/dsh` stays the shared report-check backend and is not modified.

The stack uses the unmodified upstream image
`ghcr.io/cbcoutinho/nextcloud-mcp-server:0.272.4` with
`--oauth --enable-app webdav` and `MCP_DEPLOYMENT_MODE=login_flow`.
Business rules live in the separate `nextcloud-mcp-guard` container.

## Layout

```text
/opt/nextcloud-mcp/
  docker-compose.yml
  nextcloud-mcp.env          # manual, chmod 600 root:root
  sync-nextcloud-mcp.sh
  healthcheck.sh
  guard/Dockerfile
  guard/app.py
  data/                      # tokens.db, encrypted Login Flow app passwords
```

OpenCode containers call
`https://cloud.imcmontanai.ru/nextcloud-mcp/mcp`. That public URL is the
OAuth resource identifier, so protected-resource metadata matches the
configured server URL. nginx sends `/nextcloud-mcp/mcp` to the guard on
`127.0.0.1:4050`. Other `/nextcloud-mcp/` paths stay on the upstream
server at `127.0.0.1:4051` for browser OAuth and Login Flow. Direct
console access to `nextcloud-mcp` on the internal network stays closed.
OpenCode 2.6.4 identifies itself with
`https://opencode.ai/oauth/opencode/client.json` when the MCP
authorization server advertises CIMD. Set `CIMD_ALLOWED_HOSTS=opencode.ai`
in `nextcloud-mcp.env`. Leave `ENABLE_DCR` unset: Nextcloud `oidc` has no
registration endpoint, and login_flow refuses `/oauth/register` by default.
Host `/etc/hosts` maps `cloud.imcmontanai.ru` to `127.0.0.1`, so
`opencode-ctl.sh` starts each console with
`--add-host cloud.imcmontanai.ru:host-gateway`, and the publish firewall
allows console connections to host TCP 443. Internet forward from the
publish bridge stays dropped.

The guard proxies read tools. Mutating tools ask Django:

- delete is denied
- a write, edit, move, copy, or restore of a file recorded as open in
  OnlyOffice is blocked with an instruction to use the plugin or a draft
- every mutating call is written to `ProjectAiFileAuditLog`

The existing OnlyOffice panel records an open file when
`/office/dsh/resolve/` succeeds, and refreshes that lock while the panel
session is used. `/office/ai/resolve/` uses the same resolver and
registry.

OpenCode V2 `permissions` in `deploy/opencode/opencode.json.template`
allow WebDAV reads, ask before overwrite or move, and deny `delete*`.
The same template denies shell and Code Mode and blocks reads of the
OpenCode credential store, so a model cannot refresh the MCP OAuth token.
`nc_webdav_read_file` on a `.docx` returns the visible paragraph text
unless `parse_document=raw` is requested. `nc_webdav_edit_file` on a
`.docx` is applied by the guard as a text replacement inside the Word
document, so the console can change Office files without a shell. `path`
may be a Nextcloud path, a numeric file id, or a `/f/<id>` link: the guard
resolves the id to the real path before the read or the edit. Guard-generated
MCP tool results include `resultType: complete`, which OpenCode 2.6.4
requires. Internal `tools/call` requests from the guard reuse the original
`params._meta` envelope, including `protocolVersion` and
`clientCapabilities`, and set `Mcp-Name` to the internal tool name. The
guard checks OnlyOffice locks through the Django unix socket with
`Host: localhost`, so production `ALLOWED_HOSTS` keeps `localhost` for
that internal call.

## What Deploy installs

After merge to `main`, Deploy:

- runs Django migrations, including `ProjectAiFileAuditLog`
- copies `deploy/nextcloud-mcp` with `sync-nextcloud-mcp.sh`
- rebuilds `imc-nextcloud-mcp-guard:local` when the checksum changes
- starts the stack only when `nextcloud-mcp.env` already exists
- keeps `/run/ai_app` across gunicorn restart (`RuntimeDirectoryPreserve=yes`)
- checks MCP readiness before gunicorn restart, then recreates the guard
  and requires the live unix socket only after that remount
- does not write secrets and does not reload nginx
- reconnects Nextcloud MCP on personal consoles that are already running

Changing `opencode.json.template` also rebuilds `imc-opencode` on the
next Deploy. Running user containers keep the previous config until they
are recreated.

## Local stand

`./scripts/dev_nextcloud_mcp_up.sh` starts the same images with
`deploy/nextcloud-mcp/docker-compose.local.yml`. The guard calls
`http://host.docker.internal:8000` instead of `/run/ai_app/ai_app.sock`.
The local script enables Nextcloud `oidc` and `user_oidc` and writes a
local OIDC client into the gitignored `nextcloud-mcp.env`. Production
Deploy still copies the unix-socket compose file to `/opt/nextcloud-mcp`.

## One-time manual server steps

These are not secret values and do not need a second deploy path.
Do not paste keys into chat.

1. Register a static OIDC client for the MCP server in Nextcloud
   (Administration → OpenID Connect). Do not rely on dynamic client
   registration. Set allowed scopes to
   `openid profile email offline_access files.read files.write`.
   If the client is limited to the OpenID scopes, Nextcloud drops
   `files.read` and `files.write`, and the console never receives the
   WebDAV tools.
   Keep `oidc.refresh_expire_time` at least 30 days
   (`occ config:app:set oidc refresh_expire_time --value 2592000`).
   The default refresh lifetime matches the 15-minute access token, so
   the console otherwise asks for a new Nextcloud login after a short idle.
2. Create `/opt/nextcloud-mcp/nextcloud-mcp.env` from
   `nextcloud-mcp.env.example`. Fill `NEXTCLOUD_OIDC_CLIENT_ID`,
   `NEXTCLOUD_OIDC_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY`,
   `NEXTCLOUD_HOST`, and `MCP_GUARD_INTERNAL_TOKEN`. Keep
   `CIMD_ALLOWED_HOSTS=opencode.ai` so the console can start MCP OAuth.
3. Add the same `MCP_GUARD_INTERNAL_TOKEN` to gunicorn `prod.env`.
   See `deploy/nextcloud-mcp/prod.env.nextcloud-mcp.example`.
4. Install the OAuth callback route and the host-root well-known
   discovery routes from `nginx-mcp.example.conf`, then reload nginx once.
5. Confirm the guard container can read `/run/ai_app/ai_app.sock`
   (example gunicorn unit uses group `www-data`).
6. Start the stack once if Deploy synced files before the env existed:
   `docker compose --env-file nextcloud-mcp.env up -d --build`.
7. Each pilot user completes Login Flow v2 once from the console so
   Nextcloud stores a personal app password. After that, Django connects
   Nextcloud MCP when the console starts and restores the connection if
   it drops. The user can still run `/mcp` to reconnect by hand.
