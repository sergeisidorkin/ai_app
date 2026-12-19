"""Fernet helpers for PersonalAiConsole secrets.

The key comes from ``AI_CONSOLE_FERNET_KEY`` in prod.env. Local and test
runs may derive a key from ``SECRET_KEY``. Secret values are never logged.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


class AiConsoleSecretError(RuntimeError):
    """Raised when a console secret cannot be encrypted or decrypted."""


def _fernet_key_bytes() -> bytes:
    raw = str(getattr(settings, "AI_CONSOLE_FERNET_KEY", "") or "").strip()
    if raw:
        try:
            Fernet(raw.encode("utf-8"))
            return raw.encode("utf-8")
        except (ValueError, TypeError) as exc:
            raise AiConsoleSecretError("AI_CONSOLE_FERNET_KEY имеет неверный формат.") from exc
    if not getattr(settings, "DEBUG", False) and not getattr(
        settings, "AI_CONSOLE_ALLOW_DERIVED_FERNET", False
    ):
        raise AiConsoleSecretError("Не задан AI_CONSOLE_FERNET_KEY.")
    digest = hashlib.sha256(str(settings.SECRET_KEY).encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _build_fernet() -> Fernet:
    return Fernet(_fernet_key_bytes())


def encrypt_secret(value: str) -> str:
    clean = str(value or "")
    if not clean:
        return ""
    return _build_fernet().encrypt(clean.encode("utf-8")).decode("utf-8")


def decrypt_secret(value: str) -> str:
    clean = str(value or "")
    if not clean:
        return ""
    try:
        return _build_fernet().decrypt(clean.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise AiConsoleSecretError("Не удалось расшифровать секрет персональной консоли.") from exc
