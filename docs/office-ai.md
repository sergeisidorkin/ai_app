# OnlyOffice OpenCode bridge

Phase 2 Django bridge from the OnlyOffice panel to the staff user's
personal OpenCode console. `/opt/dsh` stays the shared report-check
backend.

The plugin in `onlyoffice/ai-panel/` is a thin JS bridge. It loads
`/office/ai-panel-ui/` in an iframe, accepts `postMessage` only from
`https://imcmontanai.ru` or `http://127.0.0.1:8000`, captures the live
document, and applies edits with track revisions. When the answer contains an
`office-js` block, the plugin runs that Document API script in the editor
as a co-author: assistant track revisions stay on for the call under the
name IMC Montan AI, and the change is one undo step. The plugin keeps the
editor from crashing when it paints that review color. The open file is still
not rewritten on disk.

## Flags

- `OFFICE_AI_OPENCODE_ENABLED` defaults to `true` after the plugin switch.
  Turn it off to hide `/office/ai/*`.
- `OFFICE_DSH_ENABLED` defaults to `true`. The old `/office/dsh/*` routes
  stay available for rollback.

## URLs

- `/office/ai/bootstrap/` — login popup kept for rollback; the IMC AI panel
  no longer opens it
- `/office/ai/resolve/` — document token from the existing workspace match
- `/office/ai/ready/` — starts the personal console when the panel opens
  and returns the OpenCode session link for that document chat
- `/office/ai/models/` — lists the personal-console models for the document
  session and the model currently selected for the answer
- `/office/ai/models/select/` — switches that document session to the chosen
  model and answer variant
- `/office/ai/heartbeat/` — renews the OnlyOffice open-document lock
- `/office/ai/turns/` — starts the personal console, writes
  `live-context/<file_key>.md`, and reserves the turn
- `/office/ai/stream/<turn_id>/` — opens the OpenCode event stream, then
  submits the prompt and proxies token events
- `/office/ai-panel-ui/` and `/office/ai/panel-ui/` — iframe chat UI.
  The page is served only to a signed-in staff user and embeds a user token,
  so the panel connects to the personal console as soon as it opens.
  The panel renders answers with vendored `marked` and `DOMPurify`, shows
  the question immediately, and streams OpenCode reasoning, tool, and step
  statuses. The composer follows the OpenCode chat: a two-line input, the
  same 8px corners, a model picker under the field whose gray selection area
  hugs the model name while the picker is open and disappears after the picker
  closes, with the effort label lighter than the model name, input text aligned
  with the model name, and a 28px send control
  with the same arrow and stop-square size as OpenCode. The send control has
  three OpenCode states: a gray button with a light arrow when the field is
  empty, a dark button with a light arrow when text is entered, and a dark
  button with a light stop square while the answer is being prepared. The
  model-list chevron uses the
  OpenCode glyph, and each model row shows the OpenCode provider icon,
  including the DeepSeek whale. The
  picker shows the same effort labels as OpenCode on the model button, in the
  list, and in the effort row under the list. Hovering an effort option darkens
  it the same way as a model row.   Opening the picker and choosing a
  model update immediately from the cached catalog, then the personal console
  stores the choice. The model button stays available after the console
  connects, and a click reloads the catalog if the list did not arrive. The
  button shows the catalog name, including when the session only has the raw
  model id. While an answer is waiting, the panel shows the status
  text without a blinking caret.
  The header icon «Открыть этот же чат в полной консоли» sits between the
  panel collapse and close buttons, the same place as the Chatbot plugin
  header icon, and opens that document session through `/ai-console/`.
  The input placeholder is «Задайте IMC Montan AI какой-нибудь вопрос».
  The plugin header title is shifted right so it starts on the same left edge
  as the project-folder title and the console text below it.
  That second title shows the Nextcloud project folder of the current session.
  A finished thought is a «Мысль» row. It stays collapsed until opened. The
  OpenCode chevron stays hidden until hover, turns down as the row opens, and
  the reasoning time appears beside the label. The thought text is gray and
  hangs from a vertical line.
  A request to change the open document is carried out from an `office-js`
  block: paragraphs, tables, pictures, and charts go through the editor API
  under review as IMC Montan AI.
  The plugin ribbon name is IMC AI, the panel header is IMC Montan AI, and
  the ribbon icon is a thin outline robot in the same line weight as the other
  OnlyOffice plugin icons.
  The plugin loads with the document, so the left-rail icon is already there.
  The panel stays closed until that icon is clicked and does not open on load.

The live snapshot is stored at
`/opt/opencode/users/u-<user_id>/live-context/<file_key>.md` and is
visible in the container as `/home/opencode/live-context/<file_key>.md`.

Personal consoles keep read-only project mounts. Writes go through
Nextcloud MCP. `/opt/dsh` mounts are not changed.

A new `.docx` is created only with `nc_webdav_create_docx`. The guard
builds the Word file from `text` or from `blocks` with paragraphs,
headings, tables, Nextcloud pictures and charts, then writes it with the
user's Nextcloud token. `nc_webdav_append_docx` adds the same blocks to
the end of a closed `.docx`. `nc_webdav_write_file` refuses a `.docx`
path. Picture blocks take a Nextcloud path, not an internet URL.

## What Deploy installs

After merge to `main`, Deploy runs migrations, copies OpenCode host
files, and runs `deploy/onlyoffice/install-plugins.sh`. That script
installs the IMC AI panel GUID and removes the previous one.
Deploy does not reload nginx and does not change `/opt/dsh`.

## Local stand

The local polygon uses the same pattern as local Nextcloud, OnlyOffice, and
DSH mounts. `settings.local` points Django at repo-local helpers.
`settings.prod` still uses `/opt/opencode`, sudo, davfs, and host nginx.

1. Keep local Nextcloud and OnlyOffice up: `./scripts/dev_nextcloud_up.sh`
   and `./scripts/dev_onlyoffice_up.sh`.
2. Prepare the personal-console stand: `./scripts/dev_opencode_up.sh`.
   Put a separate local relay bearer in gitignored `.env.dev` as
   `OPENROUTER_API_KEY`. The stand then publishes the live OpenRouter
   chat catalog through `https://llm-relay-dev.imcmontanai.ru/api/v1`
   onto `corporate-gateway`. Production keeps
   `https://llm-relay.imcmontanai.ru/api/v1`.
   The same script points Django `LITELLM_BASE_URL` at
   `http://127.0.0.1:4010` and reissues stored console keys that the
   new gateway rejects. Restart `./scripts/dev_up.sh` after that so
   Django loads the local gateway URL.
3. Start Django with `./scripts/dev_up.sh` so it reads `.env.dev` and
   listens on `0.0.0.0:8000`. Open the app at `http://127.0.0.1:8000`,
   the same host used by the OnlyOffice IMC AI panel.
4. Configure Cloud SSO: `./scripts/dev_nextcloud_sso_up.sh`. The Cloud menu
   then opens the personal Nextcloud space through Django OIDC, the same
   way production uses `/apps/user_oidc/login/<providerId>`. Restart
   `./scripts/dev_up.sh` after the first SSO setup so Django loads the
   local OIDC key. Local Nextcloud stays on HTTP, so the script allows
   insecure OIDC only on this stand.
5. Start MCP: `./scripts/dev_nextcloud_mcp_up.sh`. The local script enables
   Nextcloud `oidc` and `user_oidc`, then writes a local OIDC client into
   the gitignored `nextcloud-mcp.env`.
6. Open a project document from local Nextcloud. The IMC AI panel talks
   to `http://127.0.0.1:8000`. The personal console UI is
   `http://127.0.0.1:8010`.

The local helper copies project folders from the local Nextcloud data
directory. It does not install davfs, iptables, or `/opt/opencode`.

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
