# OnlyOffice OpenCode bridge

Phase 2 Django bridge from the OnlyOffice panel to the staff user's
personal OpenCode console. `/opt/dsh` stays the shared report-check
backend.

The plugin in `onlyoffice/ai-panel/` is a thin JS bridge. It loads
`/office/ai-panel-ui/` in an iframe, accepts `postMessage` only from
`https://imcmontanai.ru` or `http://127.0.0.1:8000`, captures the live
document, and applies edits with track revisions.

## Flags

- `OFFICE_AI_OPENCODE_ENABLED` defaults to `true` after the plugin switch.
  Turn it off to hide `/office/ai/*`.
- `OFFICE_DSH_ENABLED` defaults to `true`. The old `/office/dsh/*` routes
  stay available for rollback.

## URLs

- `/office/ai/bootstrap/` — same login popup as the DSH bridge; the iframe
  origin (`https://imcmontanai.ru` or `http://127.0.0.1:8000`) is allowed
- `/office/ai/resolve/` — document token from the existing workspace match
- `/office/ai/heartbeat/` — renews the OnlyOffice open-document lock
- `/office/ai/turns/` — starts the personal console, writes
  `live-context/<file_key>.md`, and reserves the turn
- `/office/ai/stream/<turn_id>/` — opens the OpenCode event stream, then
  submits the prompt and proxies token events
- `/office/ai-panel-ui/` and `/office/ai/panel-ui/` — iframe chat UI

The live snapshot is stored at
`/opt/opencode/users/u-<user_id>/live-context/<file_key>.md` and is
visible in the container as `/home/opencode/live-context/<file_key>.md`.

Personal consoles keep read-only project mounts. Writes go through
Nextcloud MCP. `/opt/dsh` mounts are not changed.

## What Deploy installs

After merge to `main`, Deploy runs migrations, copies OpenCode host
files, and runs `deploy/onlyoffice/install-plugins.sh`. That script
installs the new Project panel GUID and removes the previous one.
Deploy does not reload nginx and does not change `/opt/dsh`.

## Remaining one-time checks

1. If the live `imcmontanai.ru` site still buffers `/`, add the
   `/office/ai/` location from `deploy/nginx.ai_app.example` with
   `proxy_buffering off` and reload nginx once.
2. SSE answers can last longer than the current gunicorn timeout of
   120 seconds. Raise that timeout before relying on long answers.
3. After Deploy, close the OnlyOffice document and open it again so the
   new plugin GUID is loaded.
4. Confirm personal console project mounts are read-only. A leftover
   writable mount is remounted read-only the next time the console starts.
