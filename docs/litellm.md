# LiteLLM Proxy

Corporate LLM gateway for personal AI consoles. The stack lives in
`/opt/litellm`, listens on `127.0.0.1:4000`, and keeps provider master keys
only in `litellm.env`. Phase 1 does not publish a public nginx site.

`/opt/dsh` and the shared report-check backend stay unchanged.

## Layout

```text
/opt/litellm/
  docker-compose.yml
  docker-compose.sglang.yml
  litellm-config.yaml
  litellm.env                 # manual, chmod 600 root:root
  litellm-healthcheck.sh
  litellm-up.sh
  sync-litellm.sh
  postgres/                   # virtual keys and spend
```

## One-time manual steps

CI/CD cannot create secrets or start the stack until the env file exists.

1. Create the directory and the secrets file on the server. Do not paste
   key values into chat.

```bash
sudo mkdir -p /opt/litellm/postgres
sudo cp /home/sergei/ai_appdir/ai_app/deploy/litellm/litellm.env.example /opt/litellm/litellm.env
sudo chmod 600 /opt/litellm/litellm.env
sudo chown root:root /opt/litellm/litellm.env
```

If the first deploy has not copied the example yet, copy it from a checkout
of `deploy/litellm/litellm.env.example`.

2. Edit `/opt/litellm/litellm.env` on the server: set `LITELLM_MASTER_KEY`,
   `LITELLM_SALT_KEY`, `POSTGRES_PASSWORD`, and the provider keys that the
   catalog uses. Keep `LITELLM_SALT_KEY` forever.

3. Add the same `LITELLM_MASTER_KEY` to the gunicorn env file
   (`~/ai_appdir/env/prod.env`) together with the other `LITELLM_*` lines
   from `deploy/litellm/prod.env.litellm.example`. Restart is handled by
   the next ordinary deploy.

4. After `litellm.env` exists, the next Deploy run starts the stack,
   installs `litellm-compose.service`, and enables it. To start immediately
   without waiting for another app deploy:

```bash
sudo bash /opt/litellm/litellm-up.sh
sudo install -m 0644 /opt/litellm/litellm-compose.service.example \
  /etc/systemd/system/litellm-compose.service
sudo systemctl daemon-reload
sudo systemctl enable --now litellm-compose.service
```

No host nginx change is required in Phase 1.

## What Deploy does automatically

After merge to `main`, `.github/workflows/deploy.yml`:

- copies `deploy/litellm` into `/opt/litellm` without touching `litellm.env`
  or `postgres/`
- installs the systemd unit
- if `litellm.env` is present, runs `litellm-up.sh` and enables the unit
- if the file is still missing, leaves the stack stopped and continues the
  app deploy

Later catalog edits in `deploy/litellm/litellm-config.yaml` ship through the
same sync path.
