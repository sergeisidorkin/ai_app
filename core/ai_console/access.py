"""Who may open a personal AI console."""

from __future__ import annotations

from django.conf import settings

from core.models import PersonalAiConsole


def console_feature_enabled() -> bool:
    return bool(getattr(settings, "AI_CONSOLE_ENABLED", True))


def user_can_open_ai_console(user) -> bool:
    if not console_feature_enabled():
        return False
    if not getattr(user, "is_authenticated", False):
        return False
    if not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        return False
    console = PersonalAiConsole.objects.filter(user=user).only("enabled").first()
    if console is not None:
        return bool(console.enabled)
    return bool(getattr(settings, "AI_CONSOLE_AUTO_PROVISION_STAFF", False))
