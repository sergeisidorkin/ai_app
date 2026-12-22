"""Keep the IMC AI side panel closed when the editor autostarts the plugin.

The icon is still inserted on the left rail. Only the automatic open is
skipped, so the panel does not flash open and closed on document load.

Document Server 9.3.1 keeps that open in the bundled documenteditor app.js.
Document Server 10.0.0 keeps it in Plugins.js:
isActivated && this.openUIPlugin(guid).
"""

import gzip
import os
import re
import sys
from pathlib import Path

GUID = "asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}"
PREVIOUS_GUIDS = (
    "asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}",
    "asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}",
    "asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}",
    "asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}",
    "asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}",
)
NEEDLE = "i&&this.openUIPlugin(e),t.pluginClose.on"
REPLACEMENT = f'i&&"{GUID}"!==e&&this.openUIPlugin(e),t.pluginClose.on'
PLUGINS_NEEDLE = "isActivated && this.openUIPlugin(guid);"
PLUGINS_REPLACEMENT = f'isActivated && "{GUID}"!==guid && this.openUIPlugin(guid);'
DS_ROOT = Path(os.environ.get("ONLYOFFICE_DS_ROOT", "/var/www/onlyoffice/documentserver"))
BUNDLES = (
    DS_ROOT / "web-apps/apps/documenteditor/main/app.js",
    DS_ROOT / "web-apps/apps/documenteditor/main/ie/app.js",
)
PLUGINS_JS = DS_ROOT / "web-apps/apps/common/main/lib/controller/Plugins.js"
API_JS = DS_ROOT / "web-apps/apps/api/documents/api.js"
CACHE_CONF = Path(os.environ.get("ONLYOFFICE_CACHE_CONF", "/etc/nginx/includes/ds-cache.conf"))
# Bump this tag whenever the skipped plugin GUID changes. Plugins.js is
# cached as immutable under the current editor version, so a GUID-only
# update leaves browsers on the previous skip and the panel opens again.
CACHE_TAG = "imcpanelclosed5"
VERSION_PREFIX_RE = re.compile(r"const ver = '(/[0-9]+\.[0-9]+\.[0-9]+-)")


def write_with_gzip(path: Path, data: bytes) -> None:
    path.chmod(0o644)
    path.write_bytes(data)
    compressed = path.with_name(path.name + ".gz")
    if compressed.is_file():
        compressed.chmod(0o644)
    compressed.write_bytes(gzip.compress(data, mtime=0))


def patch_source(path: Path, needle: str, replacement: str, previous: tuple[str, ...]) -> str:
    if not path.is_file():
        return "absent"
    text = path.read_text(encoding="utf-8")
    if replacement in text:
        return "present"
    updated = text
    for old in previous:
        if old in updated:
            updated = updated.replace(old, replacement, 1)
            break
    else:
        if needle not in updated:
            return "missing"
        updated = updated.replace(needle, replacement, 1)
    write_with_gzip(path, updated.encode("utf-8"))
    return "patched"


def patch_bundle(path: Path) -> str:
    previous = tuple(
        f'i&&"{guid}"!==e&&this.openUIPlugin(e),t.pluginClose.on' for guid in PREVIOUS_GUIDS
    )
    return patch_source(path, NEEDLE, REPLACEMENT, previous)


def patch_plugins_js(path: Path) -> str:
    previous = tuple(
        f'isActivated && "{guid}"!==guid && this.openUIPlugin(guid);' for guid in PREVIOUS_GUIDS
    )
    return patch_source(path, PLUGINS_NEEDLE, PLUGINS_REPLACEMENT, previous)


def version_prefix(text: str) -> str | None:
    match = VERSION_PREFIX_RE.search(text)
    if match:
        return match.group(1)
    for prefix in ("/10.0.0-", "/9.3.1-"):
        if prefix in text:
            return prefix
    return None


def patch_api_version() -> str:
    """api.js hardcodes the editor URL. A stale hash keeps the cached bundle that opens the panel."""
    if not API_JS.is_file():
        return "absent"
    text = API_JS.read_text(encoding="utf-8")
    prefix = version_prefix(text)
    if prefix is None:
        return "missing"
    current = f"{prefix}{CACHE_TAG}"
    if current in text:
        return "present"
    start = text.find(prefix)
    if start < 0:
        return "missing"
    end = start + len(prefix)
    while end < len(text) and (text[end].isalnum() or text[end] in "._-"):
        end += 1
    write_with_gzip(API_JS, (text[:start] + current + text[end:]).encode("utf-8"))
    return "patched"


def bump_cache_tag() -> str:
    if not CACHE_CONF.is_file():
        return "absent"
    text = CACHE_CONF.read_text(encoding="utf-8")
    updated = f'set $cache_tag "{CACHE_TAG}";\n'
    if text.strip() == updated.strip():
        return "present"
    CACHE_CONF.chmod(0o644)
    CACHE_CONF.write_text(updated, encoding="utf-8")
    return "patched"


def main() -> int:
    bundle_states = [patch_bundle(path) for path in BUNDLES]
    bundle_states.append(patch_plugins_js(PLUGINS_JS))
    if not any(state in ("patched", "present") for state in bundle_states):
        # A newer Document Server build may not match this patch. Keep deploying
        # the plugin instead of failing the whole install.
        print("skipped")
        return 0
    api_state = patch_api_version()
    tag = bump_cache_tag() if api_state in ("patched", "present") else "skipped"
    if "patched" in bundle_states or api_state == "patched" or tag == "patched":
        print("reload")
        return 0
    print("present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
