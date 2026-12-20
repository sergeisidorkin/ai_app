"""Live console model catalog helpers.

Host refresh and publish scripts import this module. It never prints or
returns provider key values. Inventory files store only provider names,
upstream ids, console aliases, and timestamps.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROVIDERS = ("siliconflow", "alibaba", "deepseek", "sglang", "openrouter")
DEFAULT_ALIAS = "Qwen/Qwen3.5-27B"
WILDCARD_RE = re.compile(r"[*]")

NON_CHAT_TOKENS = (
    "embedding",
    "text-embedding",
    "embed-",
    "-embed",
    "tts",
    "asr",
    "ocr",
    "realtime",
    "audio",
    "speech",
    "voice",
    "image",
    "livetranslate",
    "s2s",
    "wan2.",
    "wanx",
    "video",
    "t2v",
    "i2v",
    "t2i",
)
NON_CHAT_EXACT = {
    "ccai-pro",
    "tongyi-tingwu-slp",
    "qwen-coder-plus",
    "qwen2-7b-instruct",
    "decision-model",
}

PROVIDER_ROUTES = {
    "siliconflow": {
        "model": "openai/{upstream_id}",
        "api_key": "os.environ/SILICONFLOW_API_KEY",
        "api_base": "os.environ/SILICONFLOW_API_BASE",
        "requires_price": True,
    },
    "alibaba": {
        "model": "openai/{upstream_id}",
        "api_key": "os.environ/DASHSCOPE_WS_API_KEY",
        "api_base": "os.environ/DASHSCOPE_API_BASE",
        "requires_price": True,
    },
    "deepseek": {
        "model": "deepseek/{upstream_id}",
        "api_key": "os.environ/DEEPSEEK_API_KEY",
        "api_base": "https://api.deepseek.com",
        "requires_price": False,
    },
    "sglang": {
        "model": "openai/{upstream_id}",
        "api_key": "os.environ/SGLANG_API_KEY",
        "api_base": "os.environ/SGLANG_BASE_URL",
        "requires_price": False,
    },
    "openrouter": {
        "model": "openrouter/{upstream_id}",
        "api_key": "os.environ/OPENROUTER_API_KEY",
        "api_base": "os.environ/OPENROUTER_API_BASE",
        "requires_price": False,
    },
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_env_file(path: str | Path) -> dict[str, str]:
    values: dict[str, str] = {}
    text = Path(path).read_text(encoding="utf-8")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'").strip('"')
    return values


def env_present(values: dict[str, str], name: str) -> bool:
    return bool(str(values.get(name) or "").strip())


def is_chat_model(upstream_id: str) -> bool:
    model_id = str(upstream_id or "").strip()
    if not model_id or WILDCARD_RE.search(model_id):
        return False
    lowered = model_id.lower()
    if lowered in NON_CHAT_EXACT or model_id in NON_CHAT_EXACT:
        return False
    return not any(token in lowered for token in NON_CHAT_TOKENS)


def console_alias(provider: str, upstream_id: str) -> str:
    upstream_id = str(upstream_id or "").strip()
    if provider == "siliconflow":
        return upstream_id
    if provider == "alibaba":
        return f"alibaba/{upstream_id}"
    if provider == "deepseek":
        return f"deepseek/{upstream_id}"
    if provider == "sglang":
        return upstream_id
    if provider == "openrouter":
        return f"openrouter/{upstream_id}"
    raise ValueError(f"unknown provider: {provider}")


def models_url(base: str) -> str:
    root = str(base or "").rstrip("/")
    if root.endswith("/models"):
        return root
    return f"{root}/models"


def extract_model_ids(payload: Any) -> list[str]:
    rows: Iterable[Any]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            rows = data
        elif isinstance(payload.get("models"), list):
            rows = payload["models"]
        else:
            rows = []
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    ids: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, str):
            model_id = row.strip()
        elif isinstance(row, dict):
            model_id = str(row.get("id") or row.get("model") or "").strip()
        else:
            model_id = ""
        if model_id and model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
    return ids


def fetch_json(url: str, api_key: str = "", timeout: float = 25.0) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "ai-app-console-models"}
    token = str(api_key or "").strip()
    if token and token.lower() != "none":
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except URLError:
        raise RuntimeError("unreachable") from None
    except TimeoutError:
        raise RuntimeError("timeout") from None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("invalid json") from None


def chat_entries(provider: str, upstream_ids: Iterable[str]) -> list[dict[str, str]]:
    entries = []
    for upstream_id in upstream_ids:
        if not is_chat_model(upstream_id):
            continue
        entries.append(
            {
                "upstream_id": upstream_id,
                "alias": console_alias(provider, upstream_id),
            }
        )
    return entries


def empty_inventory() -> dict[str, Any]:
    return {"updated_at": "", "providers": {}}


def load_inventory(path: str | Path) -> dict[str, Any]:
    inventory_path = Path(path)
    if not inventory_path.is_file():
        return empty_inventory()
    try:
        payload = json.loads(inventory_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_inventory()
    if not isinstance(payload, dict):
        return empty_inventory()
    providers = payload.get("providers")
    if not isinstance(providers, dict):
        payload["providers"] = {}
    return payload


def write_json_atomic(path: str | Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def merge_provider_result(
    inventory: dict[str, Any],
    provider: str,
    *,
    ok: bool,
    models: list[dict[str, str]] | None = None,
    error: str = "",
    fetched_at: str | None = None,
) -> dict[str, Any]:
    merged = {
        "updated_at": fetched_at or utc_now(),
        "providers": dict(inventory.get("providers") or {}),
    }
    previous = merged["providers"].get(provider)
    previous = dict(previous) if isinstance(previous, dict) else {}
    if ok:
        merged["providers"][provider] = {
            "ok": True,
            "fetched_at": fetched_at or utc_now(),
            "models": list(models or []),
        }
        return merged
    kept_models = previous.get("models") if isinstance(previous.get("models"), list) else []
    merged["providers"][provider] = {
        "ok": False,
        "fetched_at": previous.get("fetched_at") or "",
        "last_error": str(error or "refresh failed"),
        "models": kept_models,
    }
    return merged


def inventory_models(inventory: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    providers = inventory.get("providers") if isinstance(inventory, dict) else {}
    if not isinstance(providers, dict):
        return rows
    for provider in PROVIDERS:
        block = providers.get(provider)
        if not isinstance(block, dict):
            continue
        for item in block.get("models") or []:
            if not isinstance(item, dict):
                continue
            alias = str(item.get("alias") or "").strip()
            upstream_id = str(item.get("upstream_id") or "").strip()
            if not alias or not upstream_id or alias in seen or WILDCARD_RE.search(alias):
                continue
            seen.add(alias)
            rows.append(
                {
                    "provider": provider,
                    "upstream_id": upstream_id,
                    "alias": alias,
                }
            )
    return rows


def load_seed(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("seed file must be an object")
    payload.setdefault("enabled_aliases", [])
    payload.setdefault("default_alias", DEFAULT_ALIAS)
    payload.setdefault("prices", {})
    return payload


def price_for(seed: dict[str, Any], alias: str) -> dict[str, Any]:
    prices = seed.get("prices") if isinstance(seed, dict) else {}
    raw = prices.get(alias) if isinstance(prices, dict) else None
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    for key in (
        "input_cost_per_token",
        "output_cost_per_token",
        "cache_read_input_token_cost",
    ):
        value = raw.get(key)
        if value is None or value == "":
            continue
        cleaned[key] = value
    return cleaned


def has_required_price(provider: str, alias: str, seed: dict[str, Any], price: dict[str, Any] | None = None) -> bool:
    route = PROVIDER_ROUTES.get(provider) or {}
    if not route.get("requires_price"):
        return True
    info = price if price is not None else price_for(seed, alias)
    try:
        return float(info.get("input_cost_per_token") or 0) > 0 and float(
            info.get("output_cost_per_token") or 0
        ) > 0
    except (TypeError, ValueError):
        return False


def published_aliases(live_aliases: Iterable[str], enabled_aliases: Iterable[str]) -> list[str]:
    enabled = {str(item).strip() for item in enabled_aliases if str(item).strip()}
    published = []
    seen: set[str] = set()
    for alias in live_aliases:
        name = str(alias).strip()
        if not name or name in seen or WILDCARD_RE.search(name):
            continue
        if name in enabled:
            seen.add(name)
            published.append(name)
    return published


def build_model_entry(provider: str, upstream_id: str, alias: str, price: dict[str, Any]) -> dict[str, Any]:
    route = PROVIDER_ROUTES[provider]
    entry: dict[str, Any] = {
        "model_name": alias,
        "litellm_params": {
            "model": route["model"].format(upstream_id=upstream_id),
            "api_key": route["api_key"],
            "api_base": route["api_base"],
        },
    }
    info = {}
    if provider == "sglang":
        info = {
            "input_cost_per_token": 0,
            "output_cost_per_token": 0,
        }
    else:
        for key in (
            "input_cost_per_token",
            "output_cost_per_token",
            "cache_read_input_token_cost",
        ):
            if key in price:
                info[key] = price[key]
    if info:
        entry["model_info"] = info
    return entry


def format_yaml_number(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        text = f"{value:.12f}".rstrip("0").rstrip(".")
        return text if text else "0"
    return str(value)


def render_litellm_config(model_list: list[dict[str, Any]]) -> str:
    lines = [
        "# Generated catalog for LiteLLM Proxy.",
        "# Built from the live provider inventory and the Django admin allow-list.",
        "# Provider keys stay in /opt/litellm/litellm.env as os.environ/<NAME>.",
        "# Chat models only. Do not put secrets here.",
        "",
        "model_list:",
    ]
    for item in model_list:
        lines.append(f"  - model_name: {item['model_name']}")
        lines.append("    litellm_params:")
        params = item["litellm_params"]
        for key in ("model", "api_key", "api_base"):
            if key in params:
                lines.append(f"      {key}: {params[key]}")
        info = item.get("model_info") or {}
        if info:
            lines.append("    model_info:")
            for key, value in info.items():
                lines.append(f"      {key}: {format_yaml_number(value)}")
    lines += [
        "",
        "litellm_settings:",
        "  drop_params: true",
        "  default_key_generate_params:",
        "    max_budget: 25",
        "    budget_duration: 30d",
        "    rpm_limit: 30",
        "",
        "general_settings:",
        "  master_key: os.environ/LITELLM_MASTER_KEY",
        "  database_url: os.environ/DATABASE_URL",
        "  store_model_in_db: false",
        "",
    ]
    return "\n".join(lines)


def build_published_catalog(
    inventory: dict[str, Any],
    enabled_aliases: Iterable[str],
    seed: dict[str, Any],
) -> list[dict[str, Any]]:
    live = {row["alias"]: row for row in inventory_models(inventory)}
    published = []
    for alias in published_aliases(live.keys(), enabled_aliases):
        row = live[alias]
        price = price_for(seed, alias)
        if not has_required_price(row["provider"], alias, seed, price):
            continue
        published.append(
            build_model_entry(row["provider"], row["upstream_id"], alias, price)
        )
    return published
