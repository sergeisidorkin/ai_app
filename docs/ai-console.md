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
changes. A stopped container or a stale mount set returns 403 from the
auth check, and nginx sends the browser to the wake page. Drafts stay in
`/workspace/drafts` and can be uploaded to Nextcloud
`99_AI_Черновики/<username>/`.

Until the later admin pull request, a console is opened only when
`PersonalAiConsole.enabled` is true. `AI_CONSOLE_AUTO_PROVISION_STAFF`
stays off in production.

## What Deploy installs

After merge to `main`, Deploy:

- runs Django migrations, including `PersonalAiConsole`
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
5. Enable a pilot user by creating `PersonalAiConsole` with
   `enabled=True` (Django shell) until the admin pull request lands.
