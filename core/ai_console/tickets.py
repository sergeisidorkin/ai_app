"""Signed handoff tickets and the ai.imcmontanai.ru session cookie."""

from __future__ import annotations

from django.conf import settings
from django.core import signing
from django.utils import timezone

HANDOFF_SALT = "ai-console-handoff"
COOKIE_SALT = "ai-console-cookie"


def _handoff_max_age() -> int:
    return int(getattr(settings, "AI_CONSOLE_HANDOFF_MAX_AGE", 30) or 30)


def cookie_name() -> str:
    return str(getattr(settings, "AI_CONSOLE_COOKIE_NAME", "") or "ai_console_session")


def dumps_handoff_ticket(*, user_id: int, nonce: str, session_expires_at: int) -> str:
    return signing.dumps(
        {
            "uid": int(user_id),
            "nonce": str(nonce),
            "exp": int(session_expires_at),
        },
        salt=HANDOFF_SALT,
    )


def loads_handoff_ticket(ticket: str) -> dict:
    return signing.loads(ticket, salt=HANDOFF_SALT, max_age=_handoff_max_age())


def dumps_console_cookie(*, user_id: int, session_expires_at: int) -> str:
    return signing.dumps(
        {"uid": int(user_id), "exp": int(session_expires_at)},
        salt=COOKIE_SALT,
    )


def loads_console_cookie(raw: str) -> dict:
    data = signing.loads(raw, salt=COOKIE_SALT)
    expires = int(data.get("exp") or 0)
    if expires and expires < int(timezone.now().timestamp()):
        raise signing.BadSignature("console cookie expired")
    return data


def session_expiry_timestamp(request) -> int:
    try:
        age = int(request.session.get_expiry_age())
    except Exception:
        age = int(getattr(settings, "SESSION_COOKIE_AGE", 1209600) or 1209600)
    return int(timezone.now().timestamp()) + max(age, 60)
