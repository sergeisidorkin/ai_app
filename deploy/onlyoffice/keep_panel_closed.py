"""Keep the IMC AI side panel closed when the editor autostarts the plugin.

The icon is still inserted on the left rail. Only the automatic open is
skipped, so the panel does not flash open and closed on document load.
"""

import gzip
import sys
from pathlib import Path

GUID = "asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}"
PREVIOUS_GUIDS = (
    "asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}",
    "asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}",
    "asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}",
    "asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}",
)
NEEDLE = 'i&&this.openUIPlugin(e),t.pluginClose.on'
REPLACEMENT = f'i&&"{GUID}"!==e&&this.openUIPlugin(e),t.pluginClose.on'
BUNDLES = (
    Path("/var/www/onlyoffice/documentserver/web-apps/apps/documenteditor/main/app.js"),
    Path("/var/www/onlyoffice/documentserver/web-apps/apps/documenteditor/main/ie/app.js"),
)
API_JS = Path("/var/www/onlyoffice/documentserver/web-apps/apps/api/documents/api.js")
CACHE_CONF = Path("/etc/nginx/includes/ds-cache.conf")
CACHE_TAG = "imcpanelclosed3"
VERSION_PREFIX = "/9.3.1-"


def patch_bundle(path: Path) -> str:
    if not path.is_file():
        return "absent"
    text = path.read_text(encoding="utf-8")
    if REPLACEMENT in text:
        return "present"
    updated = text
    for previous in PREVIOUS_GUIDS:
        old = f'i&&"{previous}"!==e&&this.openUIPlugin(e),t.pluginClose.on'
        if old in updated:
            updated = updated.replace(old, REPLACEMENT, 1)
            break
    else:
        if NEEDLE not in updated:
            return "missing"
        updated = updated.replace(NEEDLE, REPLACEMENT, 1)
    path.chmod(0o644)
    path.write_text(updated, encoding="utf-8")
    compressed = path.with_name(path.name + ".gz")
    if compressed.is_file():
        compressed.chmod(0o644)
    compressed.write_bytes(gzip.compress(path.read_bytes(), mtime=0))
    return "patched"


def patch_api_version() -> str:
    """api.js hardcodes the editor URL. A stale hash keeps the cached bundle that opens the panel."""
    if not API_JS.is_file():
        return "absent"
    text = API_JS.read_text(encoding="utf-8")
    current = f"{VERSION_PREFIX}{CACHE_TAG}"
    if current in text:
        return "present"
    start = text.find(VERSION_PREFIX)
    if start < 0:
        return "missing"
    end = start + len(VERSION_PREFIX)
    while end < len(text) and (text[end].isalnum() or text[end] in "._-"):
        end += 1
    API_JS.chmod(0o644)
    API_JS.write_text(text[:start] + current + text[end:], encoding="utf-8")
    compressed = API_JS.with_name(API_JS.name + ".gz")
    if compressed.is_file():
        compressed.chmod(0o644)
        compressed.write_bytes(gzip.compress(API_JS.read_bytes(), mtime=0))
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
    states = [patch_bundle(path) for path in BUNDLES]
    states.append(patch_api_version())
    if "missing" in states and "patched" not in states and "present" not in states:
        # A newer Document Server build may not match this patch. Keep deploying
        # the plugin instead of failing the whole install.
        print("skipped")
        return 0
    tag = bump_cache_tag() if "patched" in states or "present" in states else "skipped"
    if "patched" in states or tag == "patched":
        print("reload")
        return 0
    print("present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
