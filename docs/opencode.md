# Personal OpenCode image and orchestrator

Phase 1 host stack for isolated `opencode-u-<user_id>` containers.
`/opt/dsh` stays the shared report-check backend and is not modified.

The personal console UI and nginx `auth_request` are documented in
`docs/ai-console.md`.

## Layout

```text
/opt/opencode/
  Dockerfile
  sync-opencode.sh
  opencode-ctl.sh
  opencode-publish-firewall.sh
  write-user-files.py
  read-draft.py
  mount-project-ro.sh
  opencode.json.template
  brand-proxy.py
  branding/
  skills/
  project-mounts-ro/<project_id>/
  users/u-<user_id>/
```

The personal console UI is branded inside the container. `opencode serve`
listens on `127.0.0.1:4097`, and `brand-proxy.py` publishes the branded
UI on `4096`. The OpenCode binary stays unmodified, so a later
`OPENCODE_VERSION` bump does not wipe the IMC Montan tab icon or the
**IMC Montan AI** document title. Brand files live in `deploy/opencode/branding`.
The tab icon is copied from `core/static/core/icons`.

Containers join the internal Docker network `opencode-llm` for
`http://litellm:4000/v1`, and the non-internal `opencode-publish`
network so Docker can publish only `127.0.0.1:4100-4199`.
Nextcloud MCP is called at
`https://cloud.imcmontanai.ru/nextcloud-mcp/mcp`, which nginx forwards
to the guard. MCP OAuth uses OpenCode CIMD, so `nextcloud-mcp.env` must
keep `CIMD_ALLOWED_HOSTS=opencode.ai`. The console denies shell and Code
Mode, and blocks reads of the OpenCode credential store, so a model
cannot refresh or replace the MCP OAuth token. File access goes through
Nextcloud MCP tools, including text edits of `.docx` files; drafts stay
in `/workspace/drafts`. Host firewall rules on bridge `br-opencode-pub` drop new
connections from a console to the LAN or internet, drop new forwarded
connections into that bridge, allow host TCP 443 for that MCP URL, and
keep replies for published-port traffic. LiteLLM stays reachable on
`opencode-llm`.
Masquerade stays off as extra hardening, not as the isolation control.
A superuser can open internet for one personal console in Django Admin.
That exception adds a per-container allow and SNAT rule. Other consoles
stay closed. `/opt/dsh` is not modified.
After the container is healthy, Django checks Nextcloud MCP and
reconnects it when the connection is missing. The manual `/mcp` control
stays available.
nginx and `wait_healthy` keep using that loopback port.

## What Deploy installs

After merge to `main`, `.github/workflows/deploy.yml`:

- creates `/opt/opencode/{users,project-mounts-ro,skills}`
- creates the internal `opencode-llm` network when it is missing
- creates the non-internal `opencode-publish` network when it is missing
- installs and enables `opencode-publish-firewall.service`
- copies `deploy/opencode` with `sync-opencode.sh`
- rebuilds `imc-opencode:2.6.4` when the checksum changes or the image is missing
- records `.ai-app-opencode.sha256` only after that image build succeeds
- installs sudoers with `visudo -cf`
- enables `opencode-idle-reaper.timer`

No user container is started until a console request calls
`opencode-ctl.sh ensure`. A running console keeps the image it was
started from. After Deploy rebuilds `imc-opencode:2.6.4`, the next
console open recreates that container from the new image.

## Remaining one-time checks

These are not secret values and do not need a second deploy path:

1. Confirm LiteLLM is already running, so `opencode-llm` has the `litellm`
   alias. If LiteLLM was started before this alias existed, recreate the
   proxy once with the ordinary LiteLLM unit or the next Deploy.
2. Confirm `davfs2` is installed. Deploy already installs it for DSH.
3. Confirm gunicorn `prod.env` still holds the existing Nextcloud
   provisioning URL, username, and token used by `mount-project-ro.sh`.

Do not paste those values into chat.
