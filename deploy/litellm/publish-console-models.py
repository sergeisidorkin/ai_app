#!/usr/bin/env python3
"""Publish LiteLLM catalog from live inventory intersected with admin-enabled aliases."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from console_model_catalog import (  # noqa: E402
    DEFAULT_ALIAS,
    build_published_catalog,
    inventory_models,
    load_inventory,
    load_seed,
    render_litellm_config,
)


def _enabled_aliases(path: Path) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        rows = payload.get("enabled_aliases") or payload.get("models") or []
    else:
        rows = payload
    aliases = []
    for item in rows:
        alias = str(item).strip()
        if alias and "*" not in alias:
            aliases.append(alias)
    return aliases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", default="/opt/litellm/model-inventory.json")
    parser.add_argument("--enabled-file", required=True)
    parser.add_argument("--seed", default=str(HERE / "console-model-seed.json"))
    parser.add_argument("--output", default="/opt/litellm/litellm-config.yaml")
    parser.add_argument("--stamp", default="/opt/litellm/.ai-app-console-catalog.generated")
    args = parser.parse_args(argv)

    inventory = load_inventory(args.inventory)
    live = inventory_models(inventory)
    if not live:
        print("publish-console-models: inventory has no live models", file=sys.stderr)
        return 1
    enabled = _enabled_aliases(Path(args.enabled_file))
    seed = load_seed(args.seed)
    catalog = build_published_catalog(inventory, enabled, seed)
    names = [item["model_name"] for item in catalog]
    if DEFAULT_ALIAS not in names:
        print(
            f"publish-console-models: default model {DEFAULT_ALIAS} is not in the published set",
            file=sys.stderr,
        )
        return 1
    if not catalog:
        print("publish-console-models: published catalog would be empty", file=sys.stderr)
        return 1
    rendered = render_litellm_config(catalog)
    output = Path(args.output)
    previous = output.read_text(encoding="utf-8") if output.is_file() else ""
    changed = previous != rendered
    output.write_text(rendered, encoding="utf-8")
    Path(args.stamp).write_text("generated\n", encoding="utf-8")
    print(f"PUBLISHED_MODELS={len(catalog)}")
    print("LITELLM_CATALOG_CHANGED=1" if changed else "LITELLM_CATALOG_CHANGED=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
