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
  litellm-config.yaml         # generated after the first successful publish
  litellm.env                 # manual, chmod 600 root:root
  model-inventory.json        # non-secret live /models snapshot
  console-model-seed.json     # first enabled set and known prices
  refresh-model-inventory.py
  publish-console-models.py
  console-models-ctl.sh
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
- copies the git `litellm-config.yaml` only until the first generated catalog
  exists
- installs the systemd unit
- if `litellm.env` is present, runs `litellm-up.sh` and enables the unit
- refreshes live `/models` for SiliconFlow, Alibaba, DeepSeek, and SGLang
- imports that inventory into Django Admin **Модели консоли ИИ**
- publishes LiteLLM aliases that are both live and admin-enabled
- updates each personal-console virtual key allow-list to that enabled set
- if the file is still missing, leaves the stack stopped and continues the
  app deploy

OpenRouter is queried only when `OPENROUTER_API_KEY` is present. Production
must set `OPENROUTER_API_BASE=https://llm-relay.imcmontanai.ru/api/v1` and put
the relay bearer in `OPENROUTER_API_KEY`. The Moscow host cannot call
`https://openrouter.ai` directly. Local development can point the same
variables at `https://llm-relay-dev.imcmontanai.ru/api/v1`. A failed provider
refresh keeps the last good inventory for that provider. New live ids start
disabled. Missing ids are forced off. LiteLLM wildcards are not used.

## Catalog pricing

SiliconFlow and Alibaba entries call OpenAI-compatible endpoints, so LiteLLM
cannot take their cost from the OpenAI price map. Each of those models sets
`model_info.input_cost_per_token` and `output_cost_per_token`. Without those
fields an unmapped model is billed at $0 and the virtual-key budget never
moves.

Prices are USD list rates converted to cost per token:

- SiliconFlow: the public pricing page and model pages
- Alibaba: International / Singapore list prices for the workspace endpoint
  in `DASHSCOPE_API_BASE`. The base input-length tier is stored. Peak rates
  are stored where the official table splits peak and off-peak. Omni models
  use the text input and text output rates. Where a row lists both
  non-thinking and thinking output prices, the higher output rate is stored.

Models that Model Studio no longer prices for International chat
(`ccai-pro`, `tongyi-tingwu-slp`, `qwen-coder-plus`, `qwen2-7b-instruct`)
are omitted from the gateway catalog. The local SGLang model stays at $0
because it is not a paid provider call.

Long-context tiers can cost more than the stored base rate. Recheck the
provider pages when the catalog changes.
