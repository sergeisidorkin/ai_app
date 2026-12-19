"""Sidebar labels for the personal console and the shared DSH."""

from __future__ import annotations

from django.conf import settings

from core.ai_console.access import user_can_open_ai_console


def menu_mode() -> str:
    raw = str(getattr(settings, "AI_CONSOLE_MENU_MODE", "") or "replace_dsh_label").strip()
    if raw == "separate_item":
        return "separate_item"
    return "replace_dsh_label"


def build_ai_console_menu(user, context) -> dict:
    can_console = user_can_open_ai_console(user)
    can_dsh = bool(context.get("can_access_dsh") and context.get("dsh_enabled"))
    mode = menu_mode()
    show_console = can_console
    show_dsh = can_dsh
    dsh_label = "Служебный DSH"
    console_label = "Консоль ИИ"
    if mode == "separate_item":
        dsh_label = "Служебный DSH"
    return {
        "ai_console_menu_mode": mode,
        "show_ai_console_link": show_console,
        "ai_console_open_url": "/ai-console/",
        "ai_console_menu_label": console_label,
        "show_dsh_link": show_dsh,
        "dsh_menu_label": dsh_label,
        "show_ai_console_nav": show_console or show_dsh,
    }
