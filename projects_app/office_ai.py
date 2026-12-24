"""OnlyOffice bridge to the staff user's personal OpenCode console.

Document matching reuses the existing DSH resolver. The live document dump
is written only under that user's ``live-context`` directory. The OpenCode
session stays in ``/projects/<mounted project name>``.
"""

from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.db import IntegrityError, transaction

from core.ai_console.crypto import decrypt_secret
from core.ai_console.ctl import OpenCodeCtlError, write_live_context as ctl_write_live_context
from core.ai_console.projects import project_mount_name
from core.ai_console.service import AiConsoleError, ensure_console_running, get_or_create_console
from core.opencode_client import (
    DONE_TYPES,
    OpenCodeClient,
    OpenCodeClientError,
    OpenCodeSessionMissing,
    event_reasoning_delta,
    event_reasoning_ended,
    event_status_text,
    event_text_delta,
    event_text_ended,
    session_is_busy,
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
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]+$")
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


def project_folder_name(workspace) -> str:
    disk_path = str(getattr(workspace, "disk_path", "") or "").strip().rstrip("/")
    if disk_path.startswith("/") and ".." not in disk_path.split("/"):
        folder = disk_path.rsplit("/", 1)[-1].strip()
        if folder:
            return folder
    return project_mount_name(workspace)


def resolve_office_document(user, document_urls):
    require_office_ai()
    try:
        resolved = resolve_document(user, document_urls)
    except OfficeDshError as exc:
        raise OfficeAiError(exc.message, exc.status) from exc
    from checklists_app.models import ProjectWorkspace

    workspace = (
        ProjectWorkspace.objects.select_related("project")
        .filter(project_id=resolved["project_id"])
        .first()
    )
    resolved["project_folder"] = project_folder_name(workspace) if workspace is not None else ""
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
    turn = _reserve_running_turn(chat, text, selection, len(live_text), client=session)
    try:
        ensure_office_chat_session(user, workspace, file_key, client=session, chat=chat)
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
    session = client or client_for_user(turn.chat.user, ensure=False)
    resumed = bool(turn.prompt_sent)
    if resumed:
        turn = refresh_turn(turn, client=session)
        if turn.status != OfficeAiTurn.STATUS_RUNNING:
            yield _terminal_sse(turn)
            return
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
        reasoning_chunks = []
        ended_text = ""
        ended_reasoning = ""
        for event in events:
            kind = str(event.get("type") or "")
            delta = event_text_delta(event)
            reasoning = event_reasoning_delta(event)
            status = event_status_text(event)
            if delta:
                chunks.append(delta)
                yield _sse({"type": "delta", "text": delta})
            elif reasoning:
                reasoning_chunks.append(reasoning)
                yield _sse({"type": "reasoning", "text": reasoning})
            elif kind == "session.text.ended":
                ended_text = event_text_ended(event) or ended_text
            elif kind == "session.reasoning.ended":
                ended_reasoning = event_reasoning_ended(event) or ended_reasoning
                if ended_reasoning and not reasoning_chunks:
                    reasoning_chunks.append(ended_reasoning)
                    yield _sse({"type": "reasoning", "text": ended_reasoning, "replace": True})
            elif status:
                yield _sse({"type": "status", "text": status})
            if kind in DONE_TYPES:
                terminal = kind
                terminal_error = _event_error(event)
                break
        answer = "".join(chunks)
        if not answer and ended_text:
            answer = ended_text
            yield _sse({"type": "delta", "text": answer})
        if terminal == "session.execution.succeeded":
            try:
                latest = session.latest_assistant_text(turn.chat.opencode_session_id)
            except (OpenCodeClientError, AiConsoleError, OfficeAiError):
                if resumed:
                    if answer and not turn.answer:
                        turn.answer = answer
                        turn.save(update_fields=["answer", "updated_at"])
                    yield _sse(
                        {
                            "type": "error",
                            "status": turn.status,
                            "error": "Поток ответа оборвался.",
                            "answer": turn.answer or answer,
                        }
                    )
                    return
                latest = ""
            if latest:
                if latest != answer:
                    yield _sse({"type": "delta", "text": latest, "replace": True})
                answer = latest
            elif not answer:
                answer = turn.answer or ""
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
            turn.answer = answer
            turn = refresh_turn(turn, client=session)
            if turn.status != OfficeAiTurn.STATUS_RUNNING:
                yield _terminal_sse(turn)
                return
            if _session_still_busy(session, turn):
                yield _sse(
                    {
                        "type": "error",
                        "status": turn.status,
                        "error": "Поток ответа оборвался.",
                        "answer": turn.answer,
                    }
                )
                return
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
    except GeneratorExit:
        _settle_running_turn(turn, session, chunks)
        raise
    finally:
        close = getattr(stream, "close", None)
        if close:
            close()
        if turn.status == OfficeAiTurn.STATUS_RUNNING:
            _settle_running_turn(turn, session, chunks)


def _settle_running_turn(turn, session, chunks):
    if turn.status != OfficeAiTurn.STATUS_RUNNING:
        return turn
    if chunks and not turn.answer:
        turn.answer = "".join(chunks)
        turn.save(update_fields=["answer", "updated_at"])
    try:
        return refresh_turn(turn, client=session)
    except (OpenCodeClientError, AiConsoleError, OfficeAiError):
        return turn


def _session_still_busy(session, turn) -> bool:
    getter = getattr(session, "get_session", None)
    if not callable(getter) or not turn.chat.opencode_session_id:
        return False
    try:
        snapshot = getter(turn.chat.opencode_session_id)
    except (OpenCodeClientError, AiConsoleError, OfficeAiError, OpenCodeSessionMissing):
        return False
    return session_is_busy(snapshot if isinstance(snapshot, dict) else {})


def refresh_turn(turn, client=None):
    """Close a running turn when the personal console session is already idle."""
    if turn.status != OfficeAiTurn.STATUS_RUNNING:
        return turn
    if not turn.prompt_sent:
        return turn
    session = client or client_for_user(turn.chat.user, ensure=False)
    getter = getattr(session, "get_session", None)
    if not callable(getter) or not turn.chat.opencode_session_id:
        return turn
    try:
        snapshot = getter(turn.chat.opencode_session_id)
    except OpenCodeSessionMissing:
        turn.status = OfficeAiTurn.STATUS_ERROR
        turn.error = "Сессия персональной консоли больше не существует."
        turn.save(update_fields=["status", "error", "updated_at"])
        return turn
    except (OpenCodeClientError, AiConsoleError, OfficeAiError):
        return turn
    if session_is_busy(snapshot if isinstance(snapshot, dict) else {}):
        return turn
    answer = turn.answer or ""
    latest = getattr(session, "latest_assistant_text", None)
    fetched = ""
    if callable(latest):
        try:
            fetched = latest(turn.chat.opencode_session_id) or ""
        except (OpenCodeClientError, AiConsoleError, OfficeAiError):
            return turn
        if fetched:
            answer = fetched
    outcome = ""
    if isinstance(snapshot, dict):
        outcome = str(snapshot.get("outcome") or "").strip().lower()
    turn.answer = answer
    if outcome in {"failed", "error"}:
        turn.status = OfficeAiTurn.STATUS_ERROR
        turn.error = turn.error or "Консоль завершила запрос с ошибкой."
        turn.save(update_fields=["answer", "status", "error", "updated_at"])
        return turn
    if outcome in {"interrupted", "cancelled", "canceled"}:
        turn.status = OfficeAiTurn.STATUS_CANCELLED
        turn.error = turn.error or "Запрос прерван."
        turn.save(update_fields=["answer", "status", "error", "updated_at"])
        return turn
    turn.status = OfficeAiTurn.STATUS_DONE
    turn.save(update_fields=["answer", "status", "updated_at"])
    return turn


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


def office_console_open_url(session_id=""):
    next_path = "/"
    session_id = str(session_id or "").strip()
    if SESSION_ID.fullmatch(session_id):
        next_path = "/?session=" + session_id
    return "/ai-console/?" + urlencode({"next": next_path})


def ensure_office_chat_session(user, workspace, file_key, client=None, chat=None):
    require_office_ai()
    if not user_can_use_workspace(user, workspace):
        raise OfficeAiError("Нет доступа к рабочему пространству этого документа.", 403)
    if not FILE_KEY.fullmatch(file_key or ""):
        raise OfficeAiError("Токен документа не содержит файл.", 401)
    session = client or client_for_user(user)
    relative = _relative_path(user, workspace.project_id, file_key)
    if chat is None:
        chat, _created = OfficeAiChat.objects.get_or_create(
            workspace=workspace,
            user=user,
            file_key=file_key,
        )
    directory = container_project_directory(workspace)
    title = f"OnlyOffice {relative or file_key[:8]}"
    if chat.opencode_session_id and _stored_session_missing(session, chat.opencode_session_id):
        chat.opencode_session_id = ""
    if not chat.opencode_session_id:
        _store_chat_session(session, chat, directory, title)
    ensure_model = getattr(session, "ensure_session_model", None)
    if callable(ensure_model):
        try:
            ensure_model(chat.opencode_session_id)
        except OpenCodeSessionMissing:
            chat.opencode_session_id = ""
            _store_chat_session(session, chat, directory, title)
            ensure_model(chat.opencode_session_id)
    return chat


def _stored_session_missing(session, session_id):
    getter = getattr(session, "get_session", None)
    if not callable(getter) or not session_id:
        return False
    try:
        getter(session_id)
    except OpenCodeSessionMissing:
        return True
    return False


def _store_chat_session(session, chat, directory, title):
    chat.opencode_session_id = session.create_session(directory, title=title)
    chat.save(update_fields=["opencode_session_id", "updated_at"])


def prepare_office_console(user, workspace, file_key):
    try:
        chat = ensure_office_chat_session(user, workspace, file_key)
    except OpenCodeClientError as exc:
        status = getattr(exc, "status", 502) or 502
        raise OfficeAiError(str(exc), status if status >= 400 else 502) from exc
    return {
        "session_id": chat.opencode_session_id,
        "console_url": office_console_open_url(chat.opencode_session_id),
        "project_folder": project_folder_name(workspace),
    }


_MODEL_LIST_CACHE = {}
_MODEL_LIST_TTL = 20.0


def _cached_models(user, session):
    key = int(getattr(user, "pk", 0) or 0)
    now = time.monotonic()
    cached = _MODEL_LIST_CACHE.get(key)
    if cached and now - cached[0] < _MODEL_LIST_TTL:
        return cached[1]
    models = session.list_models()
    if not models:
        raise OpenCodeClientError("В персональной консоли нет доступных моделей.")
    _MODEL_LIST_CACHE[key] = (now, models)
    return models


def _console_client(user, client=None, *, ensure=False):
    if client is not None:
        return client
    return client_for_user(user, ensure=ensure)


def _with_console(user, client, action):
    session = _console_client(user, client, ensure=False)
    try:
        return action(session)
    except OpenCodeClientError:
        if client is not None:
            raise
        session = _console_client(user, client, ensure=True)
        return action(session)


def _catalog_model(models, model_id, provider_id):
    wanted_id = str(model_id or "").strip()
    wanted_provider = str(provider_id or "").strip()
    if not wanted_id:
        return None
    exact = None
    by_id = None
    for item in models or []:
        if item.get("id") != wanted_id:
            continue
        if wanted_provider and item.get("providerID") == wanted_provider:
            exact = item
            break
        if by_id is None:
            by_id = item
    return exact or by_id


def default_named_variant(variants):
    allowed = list(variants or [])
    if "medium" in allowed:
        return "medium"
    return ""


def _session_model_payload(session, session_id, models):
    current = session.get_session(session_id).get("model")
    current = current if isinstance(current, dict) else {}
    model_id = str(current.get("id") or current.get("modelID") or "").strip()
    provider_id = str(current.get("providerID") or "").strip()
    variant = str(current.get("variant") or "").strip()
    name = model_id
    variants = []
    matched = _catalog_model(models, model_id, provider_id)
    if matched:
        name = matched["name"]
        variants = list(matched.get("variants") or [])
        provider_id = matched["providerID"] or provider_id
    if not model_id or not provider_id:
        fallback = session.default_model()
        model_id = fallback["id"]
        provider_id = fallback["providerID"]
        matched = _catalog_model(models, model_id, provider_id)
        if matched:
            name = matched["name"]
            variants = list(matched.get("variants") or [])
            provider_id = matched["providerID"] or provider_id
    return {
        "id": model_id,
        "providerID": provider_id,
        "name": name or model_id,
        "variant": variant,
        "variants": variants,
    }


def office_model_catalog(user, workspace, file_key, client=None):
    def load(session):
        chat = ensure_office_chat_session(user, workspace, file_key, client=session)
        models = _cached_models(user, session)
        current = _session_model_payload(session, chat.opencode_session_id, models)
        return {
            "session_id": chat.opencode_session_id,
            "current": current,
            "models": models,
        }

    try:
        return _with_console(user, client, load)
    except OpenCodeClientError as exc:
        raise OfficeAiError(str(exc), 502) from exc


def office_select_model(user, workspace, file_key, model_id, provider_id, variant="", client=None):
    wanted_id = str(model_id or "").strip()
    wanted_provider = str(provider_id or "").strip()
    wanted_variant = str(variant or "").strip()
    if not wanted_id or not wanted_provider:
        raise OfficeAiError("Модель не выбрана.", 400)

    def select(session):
        chat = ensure_office_chat_session(user, workspace, file_key, client=session)
        models = _cached_models(user, session)
        chosen = next(
            (
                item
                for item in models
                if item["id"] == wanted_id and item["providerID"] == wanted_provider
            ),
            None,
        )
        if chosen is None:
            models = session.list_models()
            _MODEL_LIST_CACHE[int(getattr(user, "pk", 0) or 0)] = (time.monotonic(), models)
            chosen = next(
                (
                    item
                    for item in models
                    if item["id"] == wanted_id and item["providerID"] == wanted_provider
                ),
                None,
            )
        if chosen is None:
            raise OfficeAiError("Такой модели нет в персональной консоли.", 400)
        allowed = list(chosen.get("variants") or [])
        next_variant = wanted_variant
        if next_variant and allowed and next_variant not in allowed:
            next_variant = ""
        payload = {"id": chosen["id"], "providerID": chosen["providerID"]}
        if next_variant:
            payload["variant"] = next_variant
        elif allowed:
            current = session.get_session(chat.opencode_session_id).get("model")
            current_variant = ""
            current_id = ""
            current_provider = ""
            if isinstance(current, dict):
                current_variant = str(current.get("variant") or "").strip()
                current_id = str(current.get("id") or current.get("modelID") or "").strip()
                current_provider = str(current.get("providerID") or "").strip()
            named_default = default_named_variant(allowed)
            if current_id == chosen["id"] and current_provider == chosen["providerID"] and current_variant in allowed:
                payload["variant"] = current_variant
            elif named_default:
                payload["variant"] = named_default
            elif "default" in allowed:
                payload["variant"] = "default"
        session.switch_model(chat.opencode_session_id, payload)
        current = _session_model_payload(session, chat.opencode_session_id, models)
        return {
            "session_id": chat.opencode_session_id,
            "current": current,
        }

    try:
        return _with_console(user, client, select)
    except OpenCodeClientError as exc:
        raise OfficeAiError(str(exc), 502) from exc


def wake_office_console(user):
    require_office_ai()
    client_for_user(user, ensure=True)


def client_for_user(user, *, ensure=True) -> OpenCodeClient:
    try:
        console = ensure_console_running(user) if ensure else get_or_create_console(user)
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
        "Новый .docx создавай только через nextcloud_nc_webdav_create_docx: "
        "передай path и text или blocks с абзацами, заголовками, таблицами, "
        "рисунками из Nextcloud и диаграммами. "
        "В закрытый .docx дописывай через nextcloud_nc_webdav_append_docx. "
        "Не собирай ZIP, XML и base64. "
        "Открытый в OnlyOffice документ нельзя перезаписывать на диске. "
        "Меняй его содержание только кодом в блоке ```office-js. "
        "Плагин сам выполнит этот блок в редакторе как соавтор: "
        "на время выполнения включено рецензирование от имени IMC Montan AI, "
        "правка будет одним шагом отмены. "
        "Блок выполняй, когда пользователь просит добавить, изменить или удалить "
        "содержание документа: абзацы, разделы, таблицы, рисунки и диаграммы. "
        "Внутри блока — только операторы JavaScript API документа, без функции-обёртки, "
        "комментариев и markdown. Последнее выражение можно вернуть как результат. "
        "Не вызывай SetTrackRevisions и SetAssistantTrackRevisions. "
        "Каждый блок начинай с var oDoc = Api.GetDocument(). "
        "Абзац: var oPar = Api.CreateParagraph(); oPar.AddText(\"текст\"); "
        "стиль заголовка oPar.SetStyle(oDoc.GetStyle(\"Heading 1\")) или \"Заголовок 1\". "
        "Вставка в курсор: oDoc.InsertContent([oPar]). В конец: oDoc.Push(oPar). "
        "Замена: oDoc.SearchAndReplace({searchString: \"было\", replaceString: \"стало\"}). "
        "Поиск: oDoc.Search(\"текст\", false). "
        "Таблица: var oTable = Api.CreateTable(cols, rows); oDoc.Push(oTable); "
        "ячейка oTable.GetCell(row, col).GetContent().GetElement(0).AddText(\"текст\"). "
        "Рисунок по http(s) или data-ссылке, размеры в EMU (1 см = 360000): "
        "oPar.AddDrawing(Api.CreateImage(url, width, height)). "
        "Диаграмма, размеры в EMU: oPar.AddDrawing(Api.CreateChart(type, data, series, categories, width, height)), "
        "type например \"bar\", \"lineNormal\", \"pie\". "
        "Если место не указано, добавляй раздел в конец документа.",
        f"Живой снимок открытого документа: /home/opencode/live-context/{file_key}.md",
        question,
    ]
    if relative:
        parts.insert(2, f"Оригинал в проекте: {relative}")
    selected = (selection or "").strip()
    if selected:
        parts.append("Выделенный фрагмент:\n" + selected[:200000])
    return "\n\n".join(parts)


def _reserve_running_turn(chat, text, selection, live_chars, client=None):
    running = chat.turns.filter(status=OfficeAiTurn.STATUS_RUNNING).first()
    if running is not None:
        refresh_turn(running, client=client)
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
    "ensure_office_chat_session",
    "office_console_open_url",
    "prepare_office_console",
    "refresh_turn",
    "start_turn",
    "stream_turn",
    "turn_for_token",
    "wake_office_console",
]
