#!/usr/bin/env python3
"""Build the local-stand OpenRouter catalog from the development relay.

Production keeps https://llm-relay.imcmontanai.ru. This helper accepts only
https://llm-relay-dev.imcmontanai.ru/api/v1 and never writes the relay bearer
into generated files or stdout.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
LITELLM_DIR = ROOT / "deploy" / "litellm"
if str(LITELLM_DIR) not in sys.path:
    sys.path.insert(0, str(LITELLM_DIR))

from console_model_catalog import (  # noqa: E402
    build_model_entry,
    chat_entries,
    extract_model_ids,
    fetch_json,
    load_env_file,
    models_url,
)

DEV_RELAY_BASE = "https://llm-relay-dev.imcmontanai.ru/api/v1"
PROD_RELAY_HOST = "llm-relay.imcmontanai.ru"
PREFERRED_DEFAULT = "openrouter/qwen/qwen3.5-27b"
KEY_MISSING = 3


def normalize_base(value: str) -> str:
    return str(value or "").strip().rstrip("/")


def require_dev_relay(base: str) -> str:
    normalized = normalize_base(base) or DEV_RELAY_BASE
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if host == PROD_RELAY_HOST or host.endswith(".openrouter.ai") or host == "openrouter.ai":
        raise ValueError("local stand OpenRouter must use the development relay")
    if normalized != DEV_RELAY_BASE:
        raise ValueError("local stand OpenRouter must use the development relay")
    return normalized


def merge_env(root: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for name in (".env", ".env.dev"):
        path = root / name
        if path.is_file():
            values.update(load_env_file(path))
    return values


def yaml_quote(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def choose_default(aliases: list[str], requested: str = "") -> str:
    wanted = str(requested or "").strip()
    if wanted and wanted in aliases:
        return wanted
    if PREFERRED_DEFAULT in aliases:
        return PREFERRED_DEFAULT
    if not aliases:
        raise ValueError("development relay returned no chat models")
    return aliases[0]


def render_local_config(entries: list[dict[str, Any]]) -> str:
    lines = [
        "# Generated local-stand catalog. Do not put secrets here.",
        "# OpenRouter traffic goes through the development relay.",
        "",
        "model_list:",
    ]
    for item in entries:
        params = item["litellm_params"]
        lines.append(f"  - model_name: {yaml_quote(item['model_name'])}")
        lines.append("    litellm_params:")
        lines.append(f"      model: {yaml_quote(params['model'])}")
        lines.append(f"      api_key: {params['api_key']}")
        lines.append(f"      api_base: {params['api_base']}")
    lines += [
        "",
        "litellm_settings:",
        "  drop_params: true",
        "  request_timeout: 600",
        "  num_retries: 2",
        "",
        "general_settings:",
        "  master_key: os.environ/LITELLM_MASTER_KEY",
        "",
    ]
    return "\n".join(lines)


def publish_local_catalog(
    root: Path,
    *,
    fetch: Callable[..., Any] = fetch_json,
    requested_default: str = "",
) -> dict[str, Any]:
    env = merge_env(root)
    api_key = str(env.get("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        return {"ok": False, "reason": "key missing", "exit_code": KEY_MISSING}
    base = require_dev_relay(env.get("OPENROUTER_API_BASE") or DEV_RELAY_BASE)
    payload = fetch(models_url(base), api_key)
    entries_meta = chat_entries("openrouter", extract_model_ids(payload))
    if not entries_meta:
        raise RuntimeError("development relay returned no chat models")
    model_list = [
        build_model_entry("openrouter", row["upstream_id"], row["alias"], {})
        for row in entries_meta
    ]
    aliases = [row["alias"] for row in entries_meta]
    default_alias = choose_default(aliases, requested_default)
    data_dir = root / "deploy" / "opencode" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = data_dir / "litellm-openrouter.yaml"
    inventory_path = data_dir / "openrouter-inventory.json"
    default_path = data_dir / "openrouter-default.txt"
    config_text = render_local_config(model_list)
    if api_key in config_text:
        raise RuntimeError("refusing to write the relay bearer into the catalog")
    config_path.write_text(config_text, encoding="utf-8")
    inventory_path.write_text(
        json.dumps(
            {
                "relay": base,
                "default_alias": default_alias,
                "aliases": aliases,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    default_path.write_text(default_alias + "\n", encoding="utf-8")
    return {
        "ok": True,
        "relay": base,
        "default_alias": default_alias,
        "count": len(aliases),
        "config": str(config_path),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    requested = ""
    if args[:1] == ["--default"] and len(args) >= 2:
        requested = args[1]
        args = args[2:]
    if args:
        print("usage: local_openrouter_catalog.py [--default ALIAS]", file=sys.stderr)
        return 2
    try:
        result = publish_local_catalog(ROOT, requested_default=requested)
    except Exception as exc:
        print(f"local OpenRouter catalog failed: {exc}", file=sys.stderr)
        return 1
    if not result.get("ok"):
        print("OPENROUTER_API_KEY is empty in .env.dev", file=sys.stderr)
        return int(result.get("exit_code") or KEY_MISSING)
    print(f"relay={result['relay']}")
    print(f"models={result['count']}")
    print(f"default={result['default_alias']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
