"""Keep the Nextcloud MCP connection present on a personal console.

OpenCode can leave a configured remote MCP server disconnected until the
user runs the manual reconnect control. The console restores that
connection after start and whenever a later check finds it missing.
The first Nextcloud login can still require the user. Manual reconnect
stays available for troubleshooting.
"""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache

from core.ai_console.crypto import decrypt_secret
from core.models import PersonalAiConsole
from core.opencode_client import OpenCodeClient, OpenCodeClientError

NEXTCLOUD_MCP_CONFIG = {
    "type": "remote",
    "url": "https://cloud.imcmontanai.ru/nextcloud-mcp/mcp",
    "codemode": False,
}


def _restore_enabled() -> bool:
    return bool(getattr(settings, "AI_CONSOLE_MCP_RESTORE", True))


def _server_name() -> str:
    return str(getattr(settings, "AI_CONSOLE_MCP_SERVER_NAME", "") or "nextcloud").strip() or "nextcloud"


def _server_config() -> dict:
    config = dict(NEXTCLOUD_MCP_CONFIG)
    url = str(getattr(settings, "AI_CONSOLE_MCP_URL", "") or "").strip()
    if url:
        config["url"] = url
    return config


def _cache_key(user_id: int) -> str:
    return f"ai_console_mcp_restore:{int(user_id)}"


def _client_for(console: PersonalAiConsole) -> OpenCodeClient | None:
    try:
        password = decrypt_secret(console.opencode_password_encrypted)
    except Exception:
        return None
    if not password:
        return None
    base = str(getattr(settings, "OFFICE_AI_OPENCODE_BASE", "") or "").strip()
    if not base:
        base = f"http://127.0.0.1:{console.host_port}"
    timeout = float(getattr(settings, "AI_CONSOLE_MCP_TIMEOUT", 8) or 8)
    return OpenCodeClient(base, password, timeout=timeout)


def restore_console_mcp(console: PersonalAiConsole, *, force=False) -> str:
    """Return the Nextcloud MCP status after a restore attempt.

    Failures stay silent so a console can still open when MCP is down.
    """
    if not _restore_enabled():
        return ""
    if console is None or not console.enabled:
        return ""
    interval = int(getattr(settings, "AI_CONSOLE_MCP_RESTORE_INTERVAL", 60) or 60)
    cache_key = _cache_key(console.user_id)
    if not force and cache.get(cache_key):
        return str(cache.get(cache_key) or "")
    client = _client_for(console)
    if client is None:
        return ""
    name = _server_name()
    try:
        status = client.mcp_server_status(name)
        if status == "connected":
            cache.set(cache_key, status, timeout=max(interval, 1))
            return status
        if not status:
            client.add_mcp_server(name, _server_config())
        if status != "pending":
            client.connect_mcp_server(name)
        status = client.mcp_server_status(name) or status
    except OpenCodeClientError:
        return ""
    if status:
        cache.set(cache_key, status, timeout=max(interval, 1) if status == "connected" else 5)
    return status


def restore_running_console_mcp() -> list[str]:
    """Restore MCP on consoles whose containers are already running."""
    from core.ai_console.ctl import OpenCodeCtlError, container_is_running

    reports = []
    consoles = PersonalAiConsole.objects.select_related("user").filter(enabled=True).order_by("slot")
    for console in consoles:
        try:
            running = container_is_running(console.user_id)
        except OpenCodeCtlError:
            reports.append(f"user {console.user_id}: container status unavailable")
            continue
        if not running:
            continue
        status = restore_console_mcp(console, force=True) or "unknown"
        reports.append(f"user {console.user_id}: mcp={status}")
    return reports
