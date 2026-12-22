# Personal AI console

Phase 1 Django entry for isolated OpenCode containers.
`/opt/dsh` stays the shared report-check backend and is not modified.

## URLs

- `https://imcmontanai.ru/ai-console/` — wake page for a staff user with an enabled console
- `https://ai.imcmontanai.ru/_auth/handoff?ticket=...` — one-time ticket, sets the console cookie
- nginx `auth_request` calls Django `/_internal/ai-console/auth/`
- Admins keep `https://imcmontanai.ru/dsh/` as **Служебный DSH**

Gunicorn never receives the Docker socket. Wake and stop go through
`sudo /opt/opencode/opencode-ctl.sh`.

Project folders are mounted read-only and only when
`user_can_use_workspace(user, workspace)` is true. Opening the console
or a later `auth_request` rebuilds that mount set when membership
changes. A stopped container, a container started from an older image,
or a stale mount set returns 403 from the
auth check, and nginx sends the browser to the wake page. Drafts stay in
`/workspace/drafts` and can be uploaded to Nextcloud
`99_AI_Черновики/<username>/`.

The console tab uses the IMC Montan globe icon, and the document title is
**IMC Montan AI**. Host nginx stays a plain authenticated reverse proxy.

A console opens only when `PersonalAiConsole.enabled` is true.
`AI_CONSOLE_AUTO_PROVISION_STAFF` stays off in production. Superusers
enable a pilot user in Django Admin under **Персональные консоли ИИ**:
create the row, set the monthly budget, and leave the console enabled.
The same page shows LiteLLM spend and container state, and the actions
stop a container or reissue a virtual key. Changing `monthly_budget_usd`
updates the LiteLLM key budget. Secrets are not shown.

Each console also has **Выход моделей в интернет**. The default is off
for every user. When a superuser turns it on, that user's personal
console models may use webfetch and websearch, and that container may
reach the internet. Other consoles stay closed. Service DSH is unchanged.

`python manage.py check_ai_console` reports gateway health, container
state, and spend without printing keys.

Superusers also see **Модели консоли ИИ**. Each row is one live console
alias: provider id, whether it is still served, whether it is enabled for
personal consoles, and the stored price when one is known. New live ids
start disabled. A model the provider no longer lists is forced off and
cannot be turned back on. The default console model `Qwen/Qwen3.5-27B`
stays enabled. Saving the allow-list republishes LiteLLM and updates each
virtual key.

## What Deploy installs

After merge to `main`, Deploy:

- runs Django migrations, including `PersonalAiConsole` and the
  per-user internet switch
- reconnects Nextcloud MCP on personal consoles that are already running
- copies `nginx-ai.example.conf` to `/opt/opencode/`
- keeps the existing OpenCode image, sudoers, and idle-reaper install

Deploy does **not** install or reload the host nginx site.

## One-time manual server steps

These are not secret values and do not need a second deploy path.
Do not paste keys into chat.

1. Generate `AI_CONSOLE_FERNET_KEY` on the server and add it to
   `prod.env`. See `deploy/opencode/prod.env.ai-console.example`.
2. Issue a TLS certificate for `ai.imcmontanai.ru`.
3. Install `/opt/opencode/nginx-ai.example.conf` as
   `/etc/nginx/sites-available/ai.conf`, enable the site, then
   `nginx -t && systemctl reload nginx`.
4. On the existing `imcmontanai.ru` site, deny `/_internal/` and
   `/_auth/` as in `deploy/nginx.ai_app.example`.

PR-4 adds Django Admin and `check_ai_console`. Deploy is enough; there
is no extra one-time server step. After deploy, enable the pilot group
in Django Admin.

Phase 2 file access through Nextcloud MCP is documented in
`docs/nextcloud-mcp.md`. The OnlyOffice OpenCode bridge and the thin
plugin are documented in `docs/office-ai.md`. Project mounts for personal
consoles stay read-only.

The local stand is described in `docs/office-ai.md`. It uses
`deploy/opencode/opencode-ctl-local.sh` and a console proxy on
`http://127.0.0.1:8010`. Production still wakes containers through
`sudo /opt/opencode/opencode-ctl.sh`.
