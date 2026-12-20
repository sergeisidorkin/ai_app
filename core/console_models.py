"""Import the live console model inventory and publish the admin allow-list."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone

from core.models import ConsoleGatewayModel, PersonalAiConsole


class ConsoleModelsError(RuntimeError):
    pass


def _catalog():
    import sys

    deploy_dir = Path(settings.BASE_DIR) / "deploy" / "litellm"
    if str(deploy_dir) not in sys.path:
        sys.path.insert(0, str(deploy_dir))
    import console_model_catalog

    return console_model_catalog


def inventory_path() -> Path:
    raw = getattr(settings, "CONSOLE_MODELS_INVENTORY", "") or "/opt/litellm/model-inventory.json"
    return Path(raw)


def seed_path() -> Path:
    raw = getattr(settings, "CONSOLE_MODELS_SEED", "") or str(
        Path(settings.BASE_DIR) / "deploy" / "litellm" / "console-model-seed.json"
    )
    return Path(raw)


def load_seed() -> dict[str, Any]:
    return _catalog().load_seed(seed_path())


def load_inventory(path: str | Path | None = None) -> dict[str, Any]:
    catalog = _catalog()
    inventory = catalog.load_inventory(path or inventory_path())
    if catalog.inventory_models(inventory):
        return inventory
    return _inventory_from_bootstrap()


def _inventory_from_bootstrap() -> dict[str, Any]:
    catalog = _catalog()
    config_path = Path(settings.BASE_DIR) / "deploy" / "litellm" / "litellm-config.yaml"
    try:
        import yaml
    except ImportError:
        return catalog.empty_inventory()
    if not config_path.is_file():
        return catalog.empty_inventory()
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    providers: dict[str, dict[str, Any]] = {}
    for item in payload.get("model_list") or []:
        alias = str(item.get("model_name") or "").strip()
        if not alias:
            continue
        provider, upstream_id = _split_alias(alias)
        block = providers.setdefault(provider, {"ok": True, "fetched_at": "", "models": []})
        block["models"].append({"upstream_id": upstream_id, "alias": alias})
    return {"updated_at": "", "providers": providers}


def _split_alias(alias: str) -> tuple[str, str]:
    if alias.startswith("alibaba/"):
        return "alibaba", alias.split("/", 1)[1]
    if alias.startswith("deepseek/"):
        return "deepseek", alias.split("/", 1)[1]
    if alias.startswith("openrouter/"):
        return "openrouter", alias.split("/", 1)[1]
    if alias == "qwen3.8-27b-local":
        return "sglang", alias
    return "siliconflow", alias


def _price_fields(seed: dict[str, Any], alias: str) -> dict[str, Any]:
    price = _catalog().price_for(seed, alias)
    return {
        "input_cost_per_token": price.get("input_cost_per_token"),
        "output_cost_per_token": price.get("output_cost_per_token"),
        "cache_read_input_token_cost": price.get("cache_read_input_token_cost"),
    }


def can_enable_model(row: ConsoleGatewayModel, seed: dict[str, Any] | None = None) -> bool:
    if not row.present:
        return False
    seed = seed or load_seed()
    price = {
        "input_cost_per_token": row.input_cost_per_token,
        "output_cost_per_token": row.output_cost_per_token,
    }
    return _catalog().has_required_price(row.provider, row.alias, seed, price)


def import_inventory(path: str | Path | None = None, seed_file: str | Path | None = None) -> dict[str, int]:
    catalog = _catalog()
    seed = catalog.load_seed(seed_file or seed_path())
    inventory = load_inventory(path)
    live_rows = catalog.inventory_models(inventory)
    first_import = not ConsoleGatewayModel.objects.exists()
    seed_aliases = {str(item).strip() for item in seed.get("enabled_aliases") or [] if str(item).strip()}
    default_alias = str(seed.get("default_alias") or catalog.DEFAULT_ALIAS)
    now = timezone.now()
    seen: set[str] = set()
    created = updated = 0

    for item in live_rows:
        alias = item["alias"]
        seen.add(alias)
        prices = _price_fields(seed, alias)
        row, was_created = ConsoleGatewayModel.objects.get_or_create(
            alias=alias,
            defaults={
                "provider": item["provider"],
                "upstream_id": item["upstream_id"],
                "enabled": False,
                "present": True,
                **prices,
            },
        )
        row.provider = item["provider"]
        row.upstream_id = item["upstream_id"]
        row.present = True
        row.last_seen_at = now
        for field, value in prices.items():
            if value is not None:
                setattr(row, field, value)
        if first_import and alias in seed_aliases and can_enable_model(row, seed):
            row.enabled = True
        elif was_created:
            row.enabled = False
        if not row.present:
            row.enabled = False
        row.save()
        if was_created:
            created += 1
        else:
            updated += 1

    missing = 0
    for row in ConsoleGatewayModel.objects.exclude(alias__in=seen):
        changed = row.present or row.enabled
        row.present = False
        row.enabled = False
        row.save(update_fields=["present", "enabled", "updated_at"])
        if changed:
            missing += 1

    default_row = ConsoleGatewayModel.objects.filter(alias=default_alias, present=True).first()
    if default_row and can_enable_model(default_row, seed) and not default_row.enabled:
        default_row.enabled = True
        default_row.save(update_fields=["enabled", "updated_at"])

    return {
        "live": len(live_rows),
        "created": created,
        "updated": updated,
        "forced_off": missing,
        "enabled": ConsoleGatewayModel.objects.filter(enabled=True, present=True).count(),
    }


def enabled_aliases() -> list[str]:
    return list(
        ConsoleGatewayModel.objects.filter(enabled=True, present=True)
        .order_by("alias")
        .values_list("alias", flat=True)
    )


def catalog_is_managed() -> bool:
    return ConsoleGatewayModel.objects.exists()


def key_allow_list() -> list[str] | None:
    if not catalog_is_managed():
        return None
    return enabled_aliases()


def dump_enabled_payload() -> dict[str, Any]:
    return {"enabled_aliases": enabled_aliases()}


def publish_console_catalog() -> str:
    script = str(
        getattr(settings, "CONSOLE_MODELS_CTL_SCRIPT", "") or "/opt/litellm/console-models-ctl.sh"
    )
    timeout = float(getattr(settings, "CONSOLE_MODELS_CTL_TIMEOUT", 120) or 120)
    if getattr(settings, "CONSOLE_MODELS_CTL_SUDO", True):
        command = ["sudo", "-n", script, "publish"]
    else:
        command = ["bash", script, "publish"]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConsoleModelsError("Не удалось опубликовать список моделей консоли.") from exc
    if completed.returncode != 0:
        raise ConsoleModelsError("Не удалось опубликовать список моделей консоли.")
    return completed.stdout


def sync_console_key_models(client=None) -> int:
    from core.ai_console.crypto import decrypt_secret
    from core.litellm_client import LiteLLMClient, LiteLLMError

    models = key_allow_list()
    if models is None:
        return 0
    client = client or LiteLLMClient()
    if not client.is_configured():
        raise ConsoleModelsError("Шлюз LiteLLM не настроен.")
    updated = 0
    for console in PersonalAiConsole.objects.exclude(litellm_virtual_key_encrypted=""):
        try:
            key = decrypt_secret(console.litellm_virtual_key_encrypted)
        except Exception:
            continue
        if not key:
            continue
        try:
            client.update_key(key, models=models)
        except LiteLLMError as exc:
            raise ConsoleModelsError("Не удалось обновить список моделей ключа LiteLLM.") from exc
        updated += 1
    return updated
