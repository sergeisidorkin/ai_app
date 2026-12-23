"""Create, wake, and revoke a personal OpenCode console."""

from __future__ import annotations

import secrets
from datetime import timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.ai_console.access import user_can_open_ai_console
from core.ai_console.crypto import decrypt_secret, encrypt_secret
from core.ai_console.ctl import (
    OpenCodeCtlError,
    container_is_ready,
    container_status,
    ensure_container,
    set_container_internet,
    stop_container,
    sync_mounts,
    touch_container,
)
from core.ai_console.mcp import restore_console_mcp
from core.ai_console.projects import allowed_project_descriptors, projects_digest
from core.console_models import key_allow_list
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
            _issue_virtual_key(console)
            changed.extend(["litellm_virtual_key_encrypted", "litellm_key_alias"])
        if changed:
            console.save(update_fields=[*changed, "updated_at"])
        return console


def _console_key(console: PersonalAiConsole) -> str:
    if not console.litellm_virtual_key_encrypted:
        return ""
    try:
        return decrypt_secret(console.litellm_virtual_key_encrypted)
    except Exception:
        return ""


def _safe_text(text, *secrets) -> str:
    redacted = str(text or "")
    for secret in secrets:
        token = str(secret or "").strip()
        if token:
            redacted = redacted.replace(token, "[redacted]")
    return redacted


def _issue_virtual_key(console: PersonalAiConsole) -> str:
    client = LiteLLMClient()
    if not client.is_configured():
        raise AiConsoleError("Шлюз LiteLLM не настроен.", status=503)
    try:
        kwargs = {"max_budget": float(console.monthly_budget_usd)}
        models = key_allow_list()
        if models is not None:
            kwargs["models"] = models
        body = client.generate_user_key(console.user, **kwargs)
    except LiteLLMError as exc:
        fallback = _local_master_key_fallback()
        if not fallback:
            raise AiConsoleError("Не удалось выпустить ключ LiteLLM.", status=503) from exc
        key = fallback
        console.litellm_virtual_key_encrypted = encrypt_secret(key)
        console.litellm_key_alias = "local-master-key"
        return key
    key = str(body.get("key") or "").strip()
    if not key:
        raise AiConsoleError("Не удалось выпустить ключ LiteLLM.", status=503)
    console.litellm_virtual_key_encrypted = encrypt_secret(key)
    console.litellm_key_alias = litellm_key_alias(console.user)
    return key


def _local_master_key_fallback() -> str:
    if not getattr(settings, "AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK", False):
        return ""
    return str(getattr(settings, "LITELLM_MASTER_KEY", "") or "").strip()


def local_console_key_accepted(key: str) -> bool:
    token = str(key or "").strip()
    base_url = str(getattr(settings, "LITELLM_BASE_URL", "") or "").rstrip("/")
    if not token or not base_url:
        return False
    try:
        response = requests.get(
            f"{base_url}/v1/models",
            headers={"Authorization": f"Bearer {token}"},
            timeout=float(getattr(settings, "LITELLM_TIMEOUT", 30) or 30),
        )
    except requests.RequestException as exc:
        raise AiConsoleError("LiteLLM недоступен: соединение прервано или истекло время ожидания.", status=503) from exc
    return response.status_code < 400


def _write_local_runtime_key(user_id: int, key: str) -> None:
    root = str(getattr(settings, "OFFICE_AI_USERS_ROOT", "") or "").strip()
    if not root:
        return
    runtime = Path(root) / f"u-{int(user_id)}" / "runtime.env"
    if not runtime.is_file() or runtime.is_symlink():
        return
    lines = []
    seen = False
    for raw in runtime.read_text(encoding="utf-8").splitlines():
        if raw.startswith("LITELLM_VIRTUAL_KEY="):
            lines.append(f"LITELLM_VIRTUAL_KEY={key}")
            seen = True
        else:
            lines.append(raw)
    if not seen:
        lines.append(f"LITELLM_VIRTUAL_KEY={key}")
    runtime.write_text("\n".join(lines) + "\n", encoding="utf-8")
    runtime.chmod(0o600)


def refresh_local_console_gateway_keys() -> int:
    if not getattr(settings, "AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK", False):
        raise AiConsoleError("Обновление локальных ключей LiteLLM выключено.", status=403)
    refreshed = 0
    for console in PersonalAiConsole.objects.select_related("user").exclude(litellm_virtual_key_encrypted=""):
        key = _console_key(console)
        if key and local_console_key_accepted(key):
            continue
        _issue_virtual_key(console)
        console.save(update_fields=["litellm_virtual_key_encrypted", "litellm_key_alias", "updated_at"])
        new_key = _console_key(console)
        _write_local_runtime_key(console.user_id, new_key)
        try:
            stop_container(console.user_id)
        except OpenCodeCtlError:
            pass
        refreshed += 1
    return refreshed


def provision_console_secrets(console: PersonalAiConsole) -> PersonalAiConsole:
    changed = []
    if not console.opencode_password_encrypted:
        console.opencode_password_encrypted = encrypt_secret(_new_password())
        changed.append("opencode_password_encrypted")
    if not console.litellm_virtual_key_encrypted:
        _issue_virtual_key(console)
        changed.extend(["litellm_virtual_key_encrypted", "litellm_key_alias"])
    if changed:
        console.save(update_fields=[*changed, "updated_at"])
    return console


def sync_console_budget(console: PersonalAiConsole) -> None:
    key = _console_key(console)
    if not key:
        return
    client = LiteLLMClient()
    if not client.is_configured():
        raise AiConsoleError("Шлюз LiteLLM не настроен.", status=503)
    try:
        client.update_key(key, max_budget=float(console.monthly_budget_usd))
    except LiteLLMError as exc:
        raise AiConsoleError(
            _safe_text("Не удалось обновить бюджет LiteLLM.", key),
            status=503,
        ) from exc


def restore_console_access(console: PersonalAiConsole) -> None:
    if not console.enabled:
        return
    if not getattr(console.user, "is_active", False):
        return
    provision_console_secrets(console)
    key = _console_key(console)
    if not key:
        return
    client = LiteLLMClient()
    if not client.is_configured():
        raise AiConsoleError("Шлюз LiteLLM не настроен.", status=503)
    try:
        client.unblock_key(key)
    except LiteLLMError as exc:
        raise AiConsoleError("Не удалось разблокировать ключ LiteLLM.", status=503) from exc
    sync_console_budget(console)


def stop_console(console: PersonalAiConsole) -> None:
    try:
        stop_container(console.user_id)
    except OpenCodeCtlError as exc:
        raise AiConsoleError("Не удалось остановить персональную консоль ИИ.", status=503) from exc


def _revoke_virtual_key(client: LiteLLMClient, key: str) -> None:
    try:
        client.delete_key(key)
        return
    except LiteLLMError:
        pass
    try:
        client.block_key(key)
    except LiteLLMError as exc:
        raise AiConsoleError("Не удалось отозвать ключ LiteLLM.", status=503) from exc


def reissue_console_key(console: PersonalAiConsole) -> None:
    old_key = _console_key(console)
    client = LiteLLMClient()
    if not client.is_configured():
        raise AiConsoleError("Шлюз LiteLLM не настроен.", status=503)
    alias = f"{litellm_key_alias(console.user)}-r{secrets.token_hex(3)}"[:255]
    try:
        kwargs = {
            "max_budget": float(console.monthly_budget_usd),
            "key_alias": alias,
        }
        models = key_allow_list()
        if models is not None:
            kwargs["models"] = models
        body = client.generate_user_key(console.user, **kwargs)
    except LiteLLMError as exc:
        raise AiConsoleError("Не удалось выпустить ключ LiteLLM.", status=503) from exc
    new_key = str(body.get("key") or "").strip()
    if not new_key:
        raise AiConsoleError("Не удалось выпустить ключ LiteLLM.", status=503)
    if old_key:
        try:
            _revoke_virtual_key(client, old_key)
        except AiConsoleError:
            try:
                _revoke_virtual_key(client, new_key)
            except AiConsoleError:
                pass
            raise
    console.litellm_virtual_key_encrypted = encrypt_secret(new_key)
    console.litellm_key_alias = alias
    console.save(update_fields=["litellm_virtual_key_encrypted", "litellm_key_alias", "updated_at"])
    if not console.enabled or not getattr(console.user, "is_active", False):
        try:
            client.block_key(new_key)
        except LiteLLMError:
            pass
    try:
        stop_container(console.user_id)
    except OpenCodeCtlError:
        pass


def _spend_from_info(body: dict) -> tuple[object, object, object]:
    info = body.get("info") if isinstance(body.get("info"), dict) else body
    if not isinstance(info, dict):
        info = {}
    spend = info.get("spend")
    max_budget = info.get("max_budget")
    blocked = info.get("blocked")
    return spend, max_budget, blocked


def console_spend_snapshot(console: PersonalAiConsole) -> dict:
    key = _console_key(console)
    if not key:
        return {"issued": False, "spend": None, "max_budget": None, "blocked": None, "error": ""}
    client = LiteLLMClient()
    if not client.is_configured():
        return {
            "issued": True,
            "spend": None,
            "max_budget": None,
            "blocked": None,
            "error": "Шлюз LiteLLM не настроен.",
        }
    try:
        body = client.key_info(key)
    except LiteLLMError as exc:
        return {
            "issued": True,
            "spend": None,
            "max_budget": None,
            "blocked": None,
            "error": _safe_text(str(exc), key),
        }
    spend, max_budget, blocked = _spend_from_info(body)
    return {
        "issued": True,
        "spend": spend,
        "max_budget": max_budget,
        "blocked": blocked,
        "error": "",
    }


def console_container_snapshot(console: PersonalAiConsole) -> dict:
    try:
        body = container_status(console.user_id)
    except OpenCodeCtlError as exc:
        return {
            "state": "unknown",
            "mem_mb": None,
            "uptime_sec": None,
            "error": str(exc),
        }
    return {
        "state": str(body.get("state") or "unknown"),
        "mem_mb": body.get("mem_mb"),
        "uptime_sec": body.get("uptime_sec"),
        "error": "",
    }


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
        "internet_enabled": bool(console.internet_enabled),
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
        if container_is_ready(user.pk):
            if not console_mounts_are_current(user, console):
                sync_mounts(user.pk, descriptor)
        else:
            ensure_container(user.pk, console.slot, descriptor)
    except OpenCodeCtlError as exc:
        raise AiConsoleError("Не удалось запустить персональную консоль ИИ.", status=503) from exc
    remember_mounted_projects(console, descriptor["projects"])
    apply_console_internet(console)
    restore_console_mcp(console, force=True)
    touch_console(console, force=True)
    return console


def apply_console_internet(console: PersonalAiConsole) -> None:
    try:
        set_container_internet(console.user_id, bool(console.internet_enabled))
    except OpenCodeCtlError:
        pass


def recreate_console_if_running(console: PersonalAiConsole) -> None:
    try:
        running = container_is_ready(console.user_id)
    except OpenCodeCtlError:
        running = False
    if not running:
        apply_console_internet(console)
        return
    try:
        stop_container(console.user_id)
    except OpenCodeCtlError as exc:
        raise AiConsoleError("Не удалось обновить сеть персональной консоли ИИ.", status=503) from exc
    ensure_console_running(console.user)


def touch_console(console: PersonalAiConsole, *, force=False) -> None:
    now = timezone.now()
    if (
        not force
        and console.last_active is not None
        and now - console.last_active < TOUCH_THROTTLE
    ):
        restore_console_mcp(console)
        return
    console.last_active = now
    console.save(update_fields=["last_active", "updated_at"])
    try:
        touch_container(console.user_id)
    except OpenCodeCtlError:
        pass
    restore_console_mcp(console)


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
    key = _console_key(console)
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
