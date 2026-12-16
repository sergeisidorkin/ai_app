#!/usr/bin/env python3
"""Point DSH preset leak checks at the Cordis service fiber.

Cordis 4.2 stores a service as ``{ctx, name, value, ...}`` and keeps the
fiber on ``ctx.fiber``. Preset code that calls ``withinFiber(impl.fiber, ...)``
then throws ``Cannot read properties of undefined (reading 'parent')``.
Cordis 4.0.2 stores the fiber on the service itself, ``impl.fiber``. The
image pins that release, so this rewrite must not run there: applying it
makes resume throw ``reading 'fiber'`` instead.

The rewrite is idempotent. A tree that contains the package but neither the
old call nor the corrected one fails: a future package rename must not ship
the crash again in silence. Cordis 4.0.2 is the exception and exits without
editing files.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

NEEDLE = "withinFiber(impl.fiber"
REPLACEMENT = "withinFiber(impl.ctx.fiber"
PACKAGE_NAME = "dsh-agent-presets"
CORDIS_WITH_IMPL_FIBER = {"4.0.2"}


def patch_preset_fiber_lookups(modules: Path) -> tuple[int, int]:
    """Rewrite installed preset packages under ``modules``.

    Returns ``(files_rewritten, files_already_patched)``.
    """
    rewritten = 0
    already = 0
    if not modules.is_dir():
        return rewritten, already
    for package_json in modules.rglob("package.json"):
        package = package_json.parent
        if package.name != PACKAGE_NAME:
            continue
        for path in package.rglob("*.js"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            if NEEDLE in text:
                path.write_text(text.replace(NEEDLE, REPLACEMENT), encoding="utf-8")
                rewritten += 1
            elif REPLACEMENT in text:
                already += 1
    return rewritten, already


def installed_cordis_versions(modules: Path) -> set[str]:
    versions = set()
    if not modules.is_dir():
        return versions
    for package_json in modules.rglob("package.json"):
        package = package_json.parent
        if package.name != "cordis" or package.parent.name != "@deepseek-ai":
            continue
        try:
            meta = json.loads(package_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if meta.get("name") == "@deepseek-ai/cordis" and isinstance(meta.get("version"), str):
            versions.add(meta["version"])
    return versions


def cordis_keeps_fiber_on_impl(modules: Path) -> bool:
    """True when every installed Cordis keeps the service fiber on ``impl``."""
    versions = installed_cordis_versions(modules)
    return bool(versions) and versions <= CORDIS_WITH_IMPL_FIBER


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: dsh-patch-agent-preset-fiber NODE_MODULES", file=sys.stderr)
        return 2
    modules = Path(argv[1])
    if cordis_keeps_fiber_on_impl(modules):
        print(
            "cordis 4.0.2 keeps the service fiber on impl.fiber; preset lookup left unchanged",
            file=sys.stderr,
        )
        return 0
    rewritten, already = patch_preset_fiber_lookups(modules)
    if rewritten == 0 and already == 0:
        print(
            f"dsh-agent-presets under {modules} has no preset fiber lookup to correct",
            file=sys.stderr,
        )
        return 1
    print(
        f"preset fiber lookup: rewritten {rewritten}, already patched {already}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
