"""OnlyOffice bridge to the staff user's personal OpenCode console.

Document matching reuses the existing DSH resolver. The live document dump
is written only under that user's ``live-context`` directory. The OpenCode
session stays in ``/projects/<mounted project name>``.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, transaction

from core.ai_console.crypto import decrypt_secret
from core.ai_console.ctl import OpenCodeCtlError, write_live_context as ctl_write_live_context
from core.ai_console.projects import project_mount_name
from core.ai_console.service import AiConsoleError, ensure_console_running
from core.opencode_client import (
    DONE_TYPES,
    OpenCodeClient,
    OpenCodeClientError,
    event_text_delta,
)
from nextcloud_app.mcp_guard import refresh_onlyoffice_open
from nextcloud_app.models import OnlyOfficeOpenDocument
from projects_app.office_ai_models import OfficeAiChat, OfficeAiTurn
from projects_app.office_dsh import (
    OfficeDshError,
    issue_document_token,
    issue_user_token,
    read_document_token,
    read_user_token,
    resolve_document,
    user_can_use_workspace,
)

FILE_KEY = re.compile(r"^[0-9a-f]{64}$")
MAX_LIVE_CHARS = 1_000_000

PRESETS = {
    "shorten": "Сократи выделенный фрагмент. Сохрани смысл, термины и числа.",
    "check_source": (
        "Проверь выделенный фрагмент на соответствие исходным данным проекта. "
        "Укажи расхождения."
    ),
    "check_numbers": (
        "Сверь числа, единицы измерения и ссылки выделенного фрагмента "
        "с таблицами проекта."
    ),
    "translate": (
        "Переведи выделенный фрагмент на русский. "
        "Если он уже на русском, переведи на английский."
    ),
}


class OfficeAiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def office_ai_enabled() -> bool:
    return bool(getattr(settings, "OFFICE_AI_OPENCODE_ENABLED", False))


def office_dsh_enabled() -> bool:
    return bool(getattr(settings, "OFFICE_DSH_ENABLED", True))


def require_office_ai():
    if not office_ai_enabled():
        raise OfficeAiError("Мост OnlyOffice к OpenCode выключен.", 404)


def resolve_office_document(user, document_urls):
    require_office_ai()
    try:
        resolved = resolve_document(user, document_urls)
    except OfficeDshError as exc:
        raise OfficeAiError(exc.message, exc.status) from exc
    resolved["relative_path"] = _relative_path(user, resolved["project_id"], resolved["file_key"])
    resolved["console_url"] = str(getattr(settings, "AI_CONSOLE_PUBLIC_URL", "") or "").rstrip("/")
    return resolved


def start_turn(
    user,
    workspace,
    file_key,
    prompt,
    selection,
    preset,
    document_text,
    client=None,
    headings="",
    current_paragraph="",
):
    require_office_ai()
    if not user_can_use_workspace(user, workspace):
        raise OfficeAiError("Нет доступа к рабочему пространству этого документа.", 403)
    if not FILE_KEY.fullmatch(file_key or ""):
        raise OfficeAiError("Токен документа не содержит файл.", 401)
    refresh_onlyoffice_open(user, workspace, file_key)
    session = client or client_for_user(user)
    relative = _relative_path(user, workspace.project_id, file_key)
    live_text = _live_snapshot(relative, selection, document_text, headings, current_paragraph)
    write_user_live_context(user.pk, file_key, live_text)
    text = build_prompt(prompt, selection, preset, file_key, relative)
    chat, _created = OfficeAiChat.objects.get_or_create(
        workspace=workspace,
        user=user,
        file_key=file_key,
    )
    turn = _reserve_running_turn(chat, text, selection, len(live_text))
    directory = container_project_directory(workspace)
    try:
        if not chat.opencode_session_id:
            chat.opencode_session_id = session.create_session(
                directory,
                title=f"OnlyOffice {relative or file_key[:8]}",
            )
            chat.save(update_fields=["opencode_session_id", "updated_at"])
    except (OpenCodeClientError, AiConsoleError, OfficeAiError) as exc:
        turn.status = OfficeAiTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.save(update_fields=["status", "error", "updated_at"])
        status = getattr(exc, "status", 502)
        raise OfficeAiError(str(exc), status if status >= 400 else 502) from exc
    return turn


def stream_turn(turn, client=None):
    if turn.status != OfficeAiTurn.STATUS_RUNNING:
        yield _terminal_sse(turn)
        return
    session = client or client_for_user(turn.chat.user)
    chunks = []
    terminal = ""
    terminal_error = ""
    stream = None
    try:
        yield _sse({"type": "status", "text": "Контекст открытого документа обновлён."})
        opener = getattr(session, "open_event_stream", None)
        if callable(opener):
            stream = opener()
        if not turn.prompt_sent:
            session.prompt(turn.chat.opencode_session_id, turn.prompt)
            turn.prompt_sent = True
            turn.save(update_fields=["prompt_sent", "updated_at"])
        events = (
            session.iter_events(turn.chat.opencode_session_id, stream)
            if stream is not None
            else session.iter_events(turn.chat.opencode_session_id)
        )
        for event in events:
            kind = str(event.get("type") or "")
            delta = event_text_delta(event)
            if delta:
                chunks.append(delta)
                yield _sse({"type": "delta", "text": delta})
            elif kind == "permission.asked":
                yield _sse(
                    {
                        "type": "status",
                        "text": "Консоль запросила подтверждение. Откройте этот же чат в полной консоли.",
                    }
                )
            elif kind in DONE_TYPES:
                terminal = kind
                terminal_error = _event_error(event)
                break
        answer = "".join(chunks)
        if not answer:
            answer = session.latest_assistant_text(turn.chat.opencode_session_id)
            if answer:
                yield _sse({"type": "delta", "text": answer})
        turn.answer = answer
        if terminal == "session.execution.failed":
            turn.status = OfficeAiTurn.STATUS_ERROR
            turn.error = terminal_error or "Консоль завершила запрос с ошибкой."
            turn.save(update_fields=["answer", "status", "error", "updated_at"])
            yield _sse({"type": "error", "status": turn.status, "error": turn.error, "answer": turn.answer})
            return
        if terminal == "session.execution.interrupted":
            turn.status = OfficeAiTurn.STATUS_CANCELLED
            turn.error = terminal_error or "Запрос прерван."
            turn.save(update_fields=["answer", "status", "error", "updated_at"])
            yield _sse({"type": "error", "status": turn.status, "error": turn.error, "answer": turn.answer})
            return
        if terminal != "session.execution.succeeded":
            turn.status = OfficeAiTurn.STATUS_ERROR
            turn.error = "Поток консоли завершился без успешного ответа."
            turn.save(update_fields=["answer", "status", "error", "updated_at"])
            yield _sse({"type": "error", "status": turn.status, "error": turn.error, "answer": turn.answer})
            return
        turn.status = OfficeAiTurn.STATUS_DONE
        turn.save(update_fields=["answer", "status", "updated_at"])
        yield _sse({"type": "done", "status": turn.status, "answer": turn.answer})
    except (OpenCodeClientError, AiConsoleError, OfficeAiError) as exc:
        turn.status = OfficeAiTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.answer = "".join(chunks)
        turn.save(update_fields=["answer", "status", "error", "updated_at"])
        yield _sse({"type": "error", "error": turn.error, "answer": turn.answer})
    finally:
        close = getattr(stream, "close", None)
        if close:
            close()


def cancel_turn(turn, client=None):
    if turn.status != OfficeAiTurn.STATUS_RUNNING:
        return turn
    session = client or client_for_user(turn.chat.user)
    try:
        session.interrupt(turn.chat.opencode_session_id)
    except (OpenCodeClientError, AiConsoleError) as exc:
        turn.status = OfficeAiTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.save(update_fields=["status", "error", "updated_at"])
        return turn
    turn.status = OfficeAiTurn.STATUS_CANCELLED
    turn.save(update_fields=["status", "updated_at"])
    return turn


def turn_for_token(token, turn_id):
    try:
        user, workspace, file_key = read_document_token(token)
    except OfficeDshError as exc:
        raise OfficeAiError(exc.message, exc.status) from exc
    turn = (
        OfficeAiTurn.objects.select_related("chat", "chat__workspace", "chat__user")
        .filter(
            pk=turn_id,
            chat__user=user,
            chat__workspace=workspace,
            chat__file_key=file_key,
        )
        .first()
    )
    if turn is None:
        raise OfficeAiError("Запрос не найден.", 404)
    return turn


def client_for_user(user) -> OpenCodeClient:
    try:
        console = ensure_console_running(user)
        password = decrypt_secret(console.opencode_password_encrypted)
    except AiConsoleError as exc:
        raise OfficeAiError(str(exc), exc.status) from exc
    except Exception as exc:
        raise OfficeAiError("Секреты персональной консоли недоступны.", 503) from exc
    if not password:
        raise OfficeAiError("Секреты персональной консоли ещё не выпущены.", 503)
    base = str(getattr(settings, "OFFICE_AI_OPENCODE_BASE", "") or "").strip()
    if not base:
        base = f"http://127.0.0.1:{console.host_port}"
    return OpenCodeClient(base, password)


def container_project_directory(workspace) -> str:
    raw = project_mount_name(workspace)
    cleaned = re.sub(r"[\\/\n\r\t]+", " ", raw).strip().replace("..", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .") or f"project-{workspace.project_id}"
    return f"/projects/{cleaned[:120]}"


def write_user_live_context(user_id: int, file_key: str, text: str) -> Path:
    if not FILE_KEY.fullmatch(file_key or ""):
        raise OfficeAiError("Токен документа не содержит файл.", 401)
    payload = (text or "")[:MAX_LIVE_CHARS]
    root = str(getattr(settings, "OFFICE_AI_USERS_ROOT", "") or "").strip()
    if root:
        return _write_local_snapshot(Path(root), int(user_id), file_key, payload)
    try:
        ctl_write_live_context(int(user_id), file_key, payload)
    except OpenCodeCtlError as exc:
        raise OfficeAiError("Не удалось записать снимок открытого документа.", 502) from exc
    return Path("/opt/opencode/users") / f"u-{int(user_id)}" / "live-context" / f"{file_key}.md"


def live_context_path(user_id: int, file_key: str) -> Path:
    root = str(getattr(settings, "OFFICE_AI_USERS_ROOT", "") or "").strip() or "/opt/opencode/users"
    return Path(root) / f"u-{int(user_id)}" / "live-context" / f"{file_key}.md"


def build_prompt(prompt, selection, preset, file_key, relative):
    preset_text = PRESETS.get(preset or "", "")
    typed = (prompt or "").strip()
    if preset_text and typed:
        question = preset_text + "\n\n" + typed
    else:
        question = preset_text or typed
    if not question:
        raise OfficeAiError("Введите вопрос или выберите действие.", 400)
    parts = [
        "Работай с файлами текущего каталога проекта. "
        "Открытый в OnlyOffice документ нельзя перезаписывать на диске: "
        "предложи правку для плагина или сохрани черновик.",
        f"Живой снимок открытого документа: /home/opencode/live-context/{file_key}.md",
        question,
    ]
    if relative:
        parts.insert(2, f"Оригинал в проекте: {relative}")
    selected = (selection or "").strip()
    if selected:
        parts.append("Выделенный фрагмент:\n" + selected[:200000])
    return "\n\n".join(parts)


def _reserve_running_turn(chat, text, selection, live_chars):
    try:
        with transaction.atomic():
            OfficeAiChat.objects.select_for_update().get(pk=chat.pk)
            if chat.turns.filter(status=OfficeAiTurn.STATUS_RUNNING).exists():
                raise OfficeAiError("Предыдущий запрос ещё выполняется.", 409)
            return OfficeAiTurn.objects.create(
                chat=chat,
                status=OfficeAiTurn.STATUS_RUNNING,
                prompt=text,
                selection=(selection or "")[:200000],
                live_chars=int(live_chars or 0),
            )
    except IntegrityError as exc:
        raise OfficeAiError("Предыдущий запрос ещё выполняется.", 409) from exc


def _live_snapshot(relative, selection, document_text, headings="", current_paragraph=""):
    parts = ["# Открытый документ OnlyOffice", ""]
    if relative:
        parts.append(f"Путь: {relative}")
        parts.append("")
    selected = (selection or "").strip()
    if selected:
        parts.append("## Выделение")
        parts.append(selected[:200000])
        parts.append("")
    heading_text = (headings or "").strip()
    if heading_text:
        parts.append("## Заголовки")
        parts.append(heading_text[:200000])
        parts.append("")
    current = (current_paragraph or "").strip()
    if current:
        parts.append("## Текущий абзац")
        parts.append(current[:20000])
        parts.append("")
    body = (document_text or "").strip()
    parts.append("## Текст документа")
    parts.append(body[:MAX_LIVE_CHARS] if body else "(плагин не передал текст документа)")
    return "\n".join(parts)[:MAX_LIVE_CHARS]


def _relative_path(user, project_id, file_key):
    row = (
        OnlyOfficeOpenDocument.objects.filter(
            user=user,
            workspace__project_id=project_id,
            file_key=file_key,
        )
        .order_by("-updated_at")
        .first()
    )
    return str(getattr(row, "path", "") or "")


def _write_local_snapshot(root: Path, user_id: int, file_key: str, text: str) -> Path:
    user_dir = root / f"u-{user_id}"
    live_dir = user_dir / "live-context"
    live_dir.mkdir(parents=True, exist_ok=True)
    if live_dir.is_symlink() or user_dir.is_symlink():
        raise OfficeAiError("Каталог live-context недоступен.", 502)
    target = live_dir / f"{file_key}.md"
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise OfficeAiError("Каталог live-context недоступен.", 502)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o640)
    try:
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    written = os.lstat(target)
    if stat.S_ISLNK(written.st_mode) or not stat.S_ISREG(written.st_mode):
        raise OfficeAiError("Каталог live-context недоступен.", 502)
    return target


def _event_error(event: dict) -> str:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    for source in (event, data):
        for key in ("error", "message", "reason"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = value.get("message") or value.get("error") or ""
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
    return ""


def _terminal_sse(turn) -> str:
    if turn.status == OfficeAiTurn.STATUS_DONE:
        return _sse({"type": "done", "status": turn.status, "answer": turn.answer, "error": turn.error})
    return _sse(
        {
            "type": "error",
            "status": turn.status,
            "answer": turn.answer,
            "error": turn.error or "Запрос не выполнен.",
        }
    )


def _sse(payload: dict) -> str:
    import json

    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


# Re-export token helpers so views stay on one module.
__all__ = [
    "OfficeAiError",
    "cancel_turn",
    "issue_document_token",
    "issue_user_token",
    "office_ai_enabled",
    "office_dsh_enabled",
    "read_document_token",
    "read_user_token",
    "require_office_ai",
    "resolve_office_document",
    "start_turn",
    "stream_turn",
    "turn_for_token",
]
