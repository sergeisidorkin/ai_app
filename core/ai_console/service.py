"""Create, wake, and revoke a personal OpenCode console."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.ai_console.access import user_can_open_ai_console
from core.ai_console.crypto import decrypt_secret, encrypt_secret
from core.ai_console.ctl import (
    OpenCodeCtlError,
    container_is_running,
    ensure_container,
    stop_container,
    sync_mounts,
    touch_container,
)
from core.ai_console.projects import allowed_project_descriptors, projects_digest
from core.litellm_client import LiteLLMClient, LiteLLMError, litellm_key_alias
from core.models import PersonalAiConsole

PORT_BASE = 4100
SLOT_MAX = 99
TOUCH_THROTTLE = timedelta(seconds=60)


class AiConsoleError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def allocate_slot() -> int:
    used = set(PersonalAiConsole.objects.values_list("slot", flat=True))
    for slot in range(0, SLOT_MAX + 1):
        if slot not in used:
            return slot
    raise AiConsoleError("Нет свободного слота для персональной консоли.", status=503)


def _new_password() -> str:
    return secrets.token_urlsafe(32)


def get_or_create_console(user) -> PersonalAiConsole:
    if not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        raise AiConsoleError("Персональная консоль ИИ недоступна.", status=403)
    if not user_can_open_ai_console(user) and not PersonalAiConsole.objects.filter(user=user).exists():
        if not getattr(settings, "AI_CONSOLE_AUTO_PROVISION_STAFF", False):
            raise AiConsoleError("Персональная консоль ИИ не выдана.", status=403)
    with transaction.atomic():
        console = (
            PersonalAiConsole.objects.select_for_update()
            .filter(user=user)
            .first()
        )
        if console is None:
            try:
                console = PersonalAiConsole.objects.create(
                    user=user,
                    slot=allocate_slot(),
                    enabled=True,
                    monthly_budget_usd=getattr(settings, "LITELLM_DEFAULT_MAX_BUDGET", 25) or 25,
                )
            except IntegrityError:
                console = PersonalAiConsole.objects.select_for_update().filter(user=user).first()
                if console is None:
                    console = PersonalAiConsole.objects.create(
                        user=user,
                        slot=allocate_slot(),
                        enabled=True,
                        monthly_budget_usd=getattr(settings, "LITELLM_DEFAULT_MAX_BUDGET", 25) or 25,
                    )
        if not console.enabled:
            raise AiConsoleError("Доступ к персональной консоли ИИ отозван.", status=403)
        changed = []
        if not console.opencode_password_encrypted:
            console.opencode_password_encrypted = encrypt_secret(_new_password())
            changed.append("opencode_password_encrypted")
        if not console.litellm_virtual_key_encrypted:
            client = LiteLLMClient()
            if not client.is_configured():
                raise AiConsoleError("Шлюз LiteLLM не настроен.", status=503)
            try:
                body = client.generate_user_key(
                    user,
                    max_budget=float(console.monthly_budget_usd),
                )
            except LiteLLMError as exc:
                raise AiConsoleError("Не удалось выпустить ключ LiteLLM.", status=503) from exc
            console.litellm_virtual_key_encrypted = encrypt_secret(str(body.get("key") or ""))
            console.litellm_key_alias = litellm_key_alias(user)
            changed.extend(["litellm_virtual_key_encrypted", "litellm_key_alias"])
        if changed:
            console.save(update_fields=[*changed, "updated_at"])
        return console


def console_secrets(console: PersonalAiConsole) -> tuple[str, str]:
    password = decrypt_secret(console.opencode_password_encrypted)
    key = decrypt_secret(console.litellm_virtual_key_encrypted)
    if not password or not key:
        raise AiConsoleError("Секреты персональной консоли ещё не выпущены.", status=503)
    return password, key


def build_descriptor(user, console: PersonalAiConsole) -> dict:
    password, key = console_secrets(console)
    return {
        "opencode_password": password,
        "litellm_virtual_key": key,
        "projects": allowed_project_descriptors(user),
    }


def remember_mounted_projects(console: PersonalAiConsole, projects) -> None:
    digest = projects_digest(projects)
    if console.mounted_projects_digest == digest:
        return
    console.mounted_projects_digest = digest
    console.save(update_fields=["mounted_projects_digest", "updated_at"])


def console_mounts_are_current(user, console: PersonalAiConsole) -> bool:
    return console.mounted_projects_digest == projects_digest(allowed_project_descriptors(user))


def ensure_console_running(user) -> PersonalAiConsole:
    if not getattr(user, "is_active", False):
        raise AiConsoleError("Учётная запись отключена.", status=403)
    console = get_or_create_console(user)
    descriptor = build_descriptor(user, console)
    try:
        if container_is_running(user.pk):
            sync_mounts(user.pk, descriptor)
        else:
            ensure_container(user.pk, console.slot, descriptor)
    except OpenCodeCtlError as exc:
        raise AiConsoleError("Не удалось запустить персональную консоль ИИ.", status=503) from exc
    remember_mounted_projects(console, descriptor["projects"])
    touch_console(console, force=True)
    return console


def touch_console(console: PersonalAiConsole, *, force=False) -> None:
    now = timezone.now()
    if (
        not force
        and console.last_active is not None
        and now - console.last_active < TOUCH_THROTTLE
    ):
        return
    console.last_active = now
    console.save(update_fields=["last_active", "updated_at"])
    try:
        touch_container(console.user_id)
    except OpenCodeCtlError:
        pass


def issue_handoff_nonce(console: PersonalAiConsole) -> str:
    nonce = secrets.token_urlsafe(24)
    max_age = int(getattr(settings, "AI_CONSOLE_HANDOFF_MAX_AGE", 30) or 30)
    console.handoff_nonce = nonce
    console.handoff_expires_at = timezone.now() + timedelta(seconds=max_age)
    console.save(update_fields=["handoff_nonce", "handoff_expires_at", "updated_at"])
    return nonce


def consume_handoff_nonce(console: PersonalAiConsole, nonce: str) -> bool:
    expected = str(console.handoff_nonce or "")
    expires = console.handoff_expires_at
    console.handoff_nonce = ""
    console.handoff_expires_at = None
    console.save(update_fields=["handoff_nonce", "handoff_expires_at", "updated_at"])
    incoming = str(nonce or "")
    if not expected or not incoming or len(expected) != len(incoming):
        return False
    if not secrets.compare_digest(expected, incoming):
        return False
    if expires is None or expires < timezone.now():
        return False
    return True


def revoke_console_access(user, *, disable=False) -> None:
    console = PersonalAiConsole.objects.filter(user=user).first()
    if console is None:
        return
    if disable and console.enabled:
        console.enabled = False
        console.save(update_fields=["enabled", "updated_at"])
    key = ""
    if console.litellm_virtual_key_encrypted:
        try:
            key = decrypt_secret(console.litellm_virtual_key_encrypted)
        except Exception:
            key = ""
    if key:
        client = LiteLLMClient()
        if client.is_configured():
            try:
                client.block_key(key)
            except LiteLLMError:
                pass
    try:
        stop_container(user.pk)
    except OpenCodeCtlError:
        pass
