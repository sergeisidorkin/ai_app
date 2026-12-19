# Personal OpenCode image and orchestrator

Phase 1 host stack for isolated `opencode-u-<user_id>` containers.
`/opt/dsh` stays the shared report-check backend and is not modified.

The personal console UI, nginx `auth_request`, and `PersonalAiConsole`
belong to later pull requests.

## Layout

```text
/opt/opencode/
  Dockerfile
  sync-opencode.sh
  opencode-ctl.sh
  write-user-files.py
  mount-project-ro.sh
  opencode.json.template
  skills/
  project-mounts-ro/<project_id>/
  users/u-<user_id>/
```

Containers join the internal Docker network `opencode-llm` and publish
only `127.0.0.1:4100-4199`. Models go through `http://litellm:4000/v1`.

## What Deploy installs

After merge to `main`, `.github/workflows/deploy.yml`:

- creates `/opt/opencode/{users,project-mounts-ro,skills}`
- creates the internal `opencode-llm` network when it is missing
- copies `deploy/opencode` with `sync-opencode.sh`
- rebuilds `imc-opencode:2.6.4` when the checksum changes or the image is missing
- records `.ai-app-opencode.sha256` only after that image build succeeds
- installs sudoers with `visudo -cf`
- enables `opencode-idle-reaper.timer`

No user container is started until a later console request calls
`opencode-ctl.sh ensure`.

## Remaining one-time checks

These are not secret values and do not need a second deploy path:

1. Confirm LiteLLM is already running, so `opencode-llm` has the `litellm`
   alias. If LiteLLM was started before this alias existed, recreate the
   proxy once with the ordinary LiteLLM unit or the next Deploy.
2. Confirm `davfs2` is installed. Deploy already installs it for DSH.
3. Confirm gunicorn `prod.env` still holds the existing Nextcloud
   provisioning URL, username, and token used by `mount-project-ro.sh`.

Do not paste those values into chat.
