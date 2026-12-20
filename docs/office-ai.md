# OnlyOffice OpenCode bridge

Phase 2 Django bridge from the OnlyOffice panel to the staff user's
personal OpenCode console. `/opt/dsh` stays the shared report-check
backend. The current plugin still calls `/office/dsh/*` until PR-7.

## Flags

- `OFFICE_AI_OPENCODE_ENABLED` defaults to `false`. While it is off,
  `/office/ai/*` returns 404 and the old `/office/dsh/*` routes keep
  working.
- `OFFICE_DSH_ENABLED` defaults to `true`. Turn it off only to hide the
  legacy DSH bridge.

## URLs

- `/office/ai/bootstrap/` — same login popup as the DSH bridge
- `/office/ai/resolve/` — document token from the existing workspace match
- `/office/ai/turns/` — writes `live-context/<file_key>.md` and starts a prompt
- `/office/ai/stream/<turn_id>/` — SSE proxy of OpenCode token events
- `/office/ai-panel-ui/` and `/office/ai/panel-ui/` — iframe chat UI

The live snapshot is stored at
`/opt/opencode/users/u-<user_id>/live-context/<file_key>.md` and is
visible in the container as `/home/opencode/live-context/<file_key>.md`.
Gunicorn writes that file through `opencode-ctl.sh write-live-context`,
because the user directory is owned by the container UID.

## What Deploy installs

After merge to `main`, Deploy runs the `OfficeAiChat` migration and
copies `write-live-context.py` with the other OpenCode host files.
Deploy does not reload nginx and does not change `/opt/dsh`.

## Remaining one-time checks

1. Leave `OFFICE_AI_OPENCODE_ENABLED` off until the PR-7 plugin switch.
2. If the live `imcmontanai.ru` site still buffers `/`, add the
   `/office/ai/` location from `deploy/nginx.ai_app.example` with
   `proxy_buffering off` and reload nginx once.
3. SSE answers can last longer than the current gunicorn timeout of
   120 seconds. Raise that timeout before turning the bridge on.
