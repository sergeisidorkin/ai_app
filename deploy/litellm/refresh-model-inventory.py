#!/usr/bin/env python3
"""Refresh the non-secret console model inventory from live /models endpoints."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from console_model_catalog import (  # noqa: E402
    chat_entries,
    env_present,
    extract_model_ids,
    fetch_json,
    load_env_file,
    load_inventory,
    merge_provider_result,
    models_url,
    utc_now,
    write_json_atomic,
)


def _provider_specs(env: dict[str, str]) -> list[dict[str, str]]:
    siliconflow_base = env.get("SILICONFLOW_API_BASE") or "https://api.siliconflow.com/v1"
    alibaba_base = env.get("DASHSCOPE_API_BASE") or ""
    sglang_host = env.get("SGLANG_HOST_MODELS_URL") or "http://127.0.0.1:30000/v1"
    specs = [
        {
            "provider": "siliconflow",
            "url": models_url(siliconflow_base),
            "key_name": "SILICONFLOW_API_KEY",
            "required": True,
        },
        {
            "provider": "alibaba",
            "url": models_url(alibaba_base) if alibaba_base else "",
            "key_name": "DASHSCOPE_WS_API_KEY",
            "required": True,
        },
        {
            "provider": "deepseek",
            "url": "https://api.deepseek.com/models",
            "key_name": "DEEPSEEK_API_KEY",
            "required": True,
        },
        {
            "provider": "sglang",
            "url": models_url(sglang_host),
            "key_name": "SGLANG_API_KEY",
            "required": False,
        },
    ]
    if env_present(env, "OPENROUTER_API_KEY"):
        openrouter_base = env.get("OPENROUTER_API_BASE") or ""
        specs.append(
            {
                "provider": "openrouter",
                "url": models_url(openrouter_base) if openrouter_base else "",
                "key_name": "OPENROUTER_API_KEY",
                "required": True,
            }
        )
    return specs


def refresh_inventory(env: dict[str, str], inventory: dict, fetch=fetch_json) -> dict:
    current = inventory
    fetched_at = utc_now()
    for spec in _provider_specs(env):
        provider = spec["provider"]
        key_name = spec["key_name"]
        url = spec["url"]
        if spec["required"] and not env_present(env, key_name):
            current = merge_provider_result(
                current,
                provider,
                ok=False,
                error="key missing",
                fetched_at=fetched_at,
            )
            print(f"{provider}: skipped, key missing")
            continue
        if not url:
            current = merge_provider_result(
                current,
                provider,
                ok=False,
                error="base url missing",
                fetched_at=fetched_at,
            )
            print(f"{provider}: skipped, base url missing")
            continue
        try:
            payload = fetch(url, env.get(key_name, ""), 25.0)
            models = chat_entries(provider, extract_model_ids(payload))
        except Exception as exc:
            current = merge_provider_result(
                current,
                provider,
                ok=False,
                error=str(exc) or "refresh failed",
                fetched_at=fetched_at,
            )
            print(f"{provider}: refresh failed, kept last inventory")
            continue
        current = merge_provider_result(
            current,
            provider,
            ok=True,
            models=models,
            fetched_at=fetched_at,
        )
        print(f"{provider}: {len(models)} chat models")
    current["updated_at"] = fetched_at
    return current


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default="/opt/litellm/litellm.env")
    parser.add_argument("--inventory", default="/opt/litellm/model-inventory.json")
    args = parser.parse_args(argv)
    env_path = Path(args.env_file)
    if not env_path.is_file():
        print("refresh-model-inventory: env file is missing", file=sys.stderr)
        return 1
    env = load_env_file(env_path)
    inventory = refresh_inventory(env, load_inventory(args.inventory))
    write_json_atomic(args.inventory, inventory, mode=0o644)
    print(f"wrote {args.inventory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
