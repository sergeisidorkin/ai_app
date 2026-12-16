#!/usr/bin/env python3
"""Point DSH preset leak checks at the Cordis service fiber.

Cordis stores a service as ``{ctx, name, value, ...}``. The fiber is
``ctx.fiber``. ``@deepseek-ai/dsh-agent-presets`` 0.1.5-rc.1 calls
``withinFiber(impl.fiber, ...)``. ``impl.fiber`` is undefined, so the first
service in the store throws ``Cannot read properties of undefined (reading
'parent')`` once a preset's rows have actually started. That is the
``standard`` preset failure when a web session is resumed. Headless report
checks never mount that preset, so they keep working.

The rewrite is idempotent. A tree that contains the package but neither the
old call nor the corrected one fails: a future package rename must not ship
the crash again in silence.
"""

from __future__ import annotations

import sys
from pathlib import Path

NEEDLE = "withinFiber(impl.fiber"
REPLACEMENT = "withinFiber(impl.ctx.fiber"
PACKAGE_NAME = "dsh-agent-presets"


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


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: dsh-patch-agent-preset-fiber NODE_MODULES", file=sys.stderr)
        return 2
    modules = Path(argv[1])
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
