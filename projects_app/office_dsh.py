"""Staff bridge from the OnlyOffice panel to one DSH session per document.

The plugin sends a document URL, never a workspace path. The bridge resolves
that URL to a Nextcloud storage path by file id or share-relative path, matches
the longest ready ProjectWorkspace.disk_path, then hands the plugin a signed
token. Every later turn checks the token again and opens the session only in
that workspace's mount.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import IntegrityError, transaction

from checklists_app.models import ProjectWorkspace
from core.dsh_session import DshSessionClient, DshSessionError
from projects_app.office_dsh_models import OfficeDshChat, OfficeDshTurn
from projects_app.office_dsh_mount import attach_project_workspace_to_dsh

USER_SALT = "office-dsh-user"
DOCUMENT_SALT = "office-dsh-document"

PRESETS = {
    "shorten": "Сократи выделенный фрагмент. Сохрани смысл, термины и числа.",
    "summarize": "Кратко перескажи выделенный фрагмент.",
    "translate": (
        "Переведи выделенный фрагмент на русский. "
        "Если он уже на русском, переведи на английский."
    ),
}

_PATH_AFTER = "/\\?#&"
_FILE_ID_IN_TEXT = re.compile(
    r"(?:/index\.php)?/f/(\d+)"
    r"|/apps/onlyoffice/(\d+)(?:/|$|\?)"
    r"|/apps/files/files/(\d+)"
    r"|[?&](?:fileId|fileid|file_id)=(\d+)",
    re.IGNORECASE,
)
_UNMATCHED_DOCUMENT = "Документ не лежит в готовом рабочем пространстве проекта."


class OfficeDshError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def issue_user_token(user):
    return signing.dumps({"uid": user.pk}, salt=USER_SALT)


def read_user_token(token):
    user = _user_from_token(token, USER_SALT, settings.OFFICE_DSH_USER_TOKEN_TTL)
    return user


def issue_document_token(user, workspace, file_key):
    return signing.dumps(
        {"uid": user.pk, "project_id": workspace.project_id, "file_key": file_key},
        salt=DOCUMENT_SALT,
    )


def read_document_token(token):
    data = _loads(token, DOCUMENT_SALT, settings.OFFICE_DSH_DOCUMENT_TOKEN_TTL)
    user = _staff_user(data.get("uid"))
    try:
        project_id = int(data.get("project_id"))
    except (TypeError, ValueError) as exc:
        raise OfficeDshError("Токен документа не содержит проект.", 401) from exc
    file_key = str(data.get("file_key") or "")
    if len(file_key) != 64:
        raise OfficeDshError("Токен документа не содержит файл.", 401)
    workspace = (
        ProjectWorkspace.objects.select_related("project", "created_by")
        .filter(project_id=project_id)
        .first()
    )
    if workspace is None:
        raise OfficeDshError("Рабочее пространство не найдено.", 404)
    _require_ready_member(user, workspace)
    return user, workspace, file_key


def user_can_use_workspace(user, workspace):
    if not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    if workspace.created_by_id and workspace.created_by_id == user.pk:
        return True
    project = workspace.project
    from nextcloud_app.workspace import (
        _confirmed_project_performer_users,
        _project_permission_editor_employees,
        _resolve_project_manager_employee,
    )

    manager = _resolve_project_manager_employee(project)
    if manager is not None and getattr(manager, "user_id", None) == user.pk:
        return True
    for employee in _project_permission_editor_employees(project, manager):
        if getattr(employee, "user_id", None) == user.pk:
            return True
    return any(member.pk == user.pk for member in _confirmed_project_performer_users(project))


def resolve_document(user, document_urls):
    if not getattr(user, "is_staff", False) or not getattr(user, "is_active", False):
        raise OfficeDshError("Плагин доступен только сотрудникам.", 403)
    urls = [str(item or "")[:4000] for item in (document_urls or []) if str(item or "").strip()]
    if not urls:
        raise OfficeDshError("Плагин не передал адрес документа.", 400)
    match = _longest_ready_match(urls[:20])
    if match is None:
        raise OfficeDshError(_UNMATCHED_DOCUMENT, 404)
    workspace, file_key, relative = match
    if not user_can_use_workspace(user, workspace):
        raise OfficeDshError("Нет доступа к рабочему пространству этого документа.", 403)
    _require_project_cwd(workspace)
    from nextcloud_app.mcp_guard import remember_onlyoffice_open

    remember_onlyoffice_open(user, workspace, relative, file_key)
    return {
        "document_token": issue_document_token(user, workspace, file_key),
        "project_id": workspace.project_id,
        "file_key": file_key,
    }


def start_turn(user, workspace, file_key, prompt, selection, preset, client=None):
    _require_ready_member(user, workspace)
    from nextcloud_app.mcp_guard import refresh_onlyoffice_open

    refresh_onlyoffice_open(user, workspace, file_key)
    mounted = attach_project_workspace_to_dsh(workspace, preserve_on_failure=True)
    if not mounted.ok:
        raise OfficeDshError("Корень DSH не смонтирован: " + mounted.message, 502)
    workspace.refresh_from_db()
    _require_project_cwd(workspace)
    text = build_prompt(prompt, selection, preset)
    chat, _created = OfficeDshChat.objects.get_or_create(
        workspace=workspace,
        user=user,
        file_key=file_key,
    )
    turn = _reserve_running_turn(chat, text, selection)
    session = client or DshSessionClient()
    try:
        if not chat.dsh_session_id:
            chat.dsh_session_id = session.create(workspace.dsh_cwd)
            chat.save(update_fields=["dsh_session_id"])
        turn.baseline_seq = session.max_seq(chat.dsh_session_id)
        turn.save(update_fields=["baseline_seq", "updated_at"])
        session.prompt(chat.dsh_session_id, text)
    except DshSessionError as exc:
        turn.status = OfficeDshTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.save(update_fields=["status", "error", "updated_at"])
        raise OfficeDshError(str(exc), 502) from exc
    return turn


def _reserve_running_turn(chat, text, selection):
    """One running turn per chat, reserved before any DSH call."""
    try:
        with transaction.atomic():
            OfficeDshChat.objects.select_for_update().get(pk=chat.pk)
            if chat.turns.filter(status=OfficeDshTurn.STATUS_RUNNING).exists():
                raise OfficeDshError("Предыдущий запрос ещё выполняется.", 409)
            return OfficeDshTurn.objects.create(
                chat=chat,
                status=OfficeDshTurn.STATUS_RUNNING,
                prompt=text,
                selection=(selection or "")[:200000],
                baseline_seq=0,
            )
    except IntegrityError as exc:
        raise OfficeDshError("Предыдущий запрос ещё выполняется.", 409) from exc


def refresh_turn(turn, client=None):
    if turn.status != OfficeDshTurn.STATUS_RUNNING:
        return turn
    session = client or DshSessionClient()
    try:
        snapshot = session.page(turn.chat.dsh_session_id, turn.baseline_seq)
    except DshSessionError as exc:
        turn.status = OfficeDshTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.save(update_fields=["status", "error", "updated_at"])
        return turn
    turn.answer = snapshot.text
    if snapshot.done:
        turn.status = OfficeDshTurn.STATUS_DONE
    turn.save(update_fields=["answer", "status", "updated_at"])
    return turn


def cancel_turn(turn, client=None):
    if turn.status != OfficeDshTurn.STATUS_RUNNING:
        return turn
    session = client or DshSessionClient()
    try:
        session.cancel(turn.chat.dsh_session_id)
    except DshSessionError as exc:
        turn.status = OfficeDshTurn.STATUS_ERROR
        turn.error = str(exc)
        turn.save(update_fields=["status", "error", "updated_at"])
        return turn
    turn.status = OfficeDshTurn.STATUS_CANCELLED
    turn.save(update_fields=["status", "updated_at"])
    return turn


def build_prompt(prompt, selection, preset):
    preset_text = PRESETS.get(preset or "", "")
    typed = (prompt or "").strip()
    if preset_text and typed:
        question = preset_text + "\n\n" + typed
    else:
        question = preset_text or typed
    if not question:
        raise OfficeDshError("Введите вопрос или выберите действие.", 400)
    parts = [
        "Работай только с файлами текущего каталога. Это рабочее пространство одного проекта. "
        "Не выходи в другие каталоги.",
        question,
    ]
    selected = (selection or "").strip()
    if selected:
        parts.append("Выделенный фрагмент:\n" + selected[:200000])
    return "\n\n".join(parts)


def turn_for_token(token, turn_id):
    user, workspace, file_key = read_document_token(token)
    turn = (
        OfficeDshTurn.objects.select_related("chat", "chat__workspace", "chat__user")
        .filter(
            pk=turn_id,
            chat__user=user,
            chat__workspace=workspace,
            chat__file_key=file_key,
        )
        .first()
    )
    if turn is None:
        raise OfficeDshError("Запрос не найден.", 404)
    return turn


def _require_ready_member(user, workspace):
    if not user_can_use_workspace(user, workspace):
        raise OfficeDshError("Нет доступа к рабочему пространству этого документа.", 403)
    if not workspace.dsh_ready:
        raise OfficeDshError("Корень DSH для этого пространства не готов.", 409)


def _require_project_cwd(workspace):
    root = (getattr(settings, "OFFICE_DSH_CONTAINER_MOUNT_ROOT", "") or "/mnt/dsh-projects").rstrip("/")
    token = (workspace.dsh_mount_token or "").strip()
    cwd = (workspace.dsh_cwd or "").rstrip("/")
    expected = f"{root}/{token}"
    if len(token) != 32 or cwd != expected:
        raise OfficeDshError("Каталог сессии не является корнем этого проекта.", 409)


def _longest_ready_match(document_urls):
    rows = list(ProjectWorkspace.objects.filter(dsh_ready=True).select_related("project", "created_by"))
    rows.sort(key=lambda row: len((row.disk_path or "").rstrip("/")), reverse=True)
    texts = list(_url_texts(document_urls))
    extra_ids = []
    for payload in _onlyoffice_doc_payloads(document_urls):
        file_id = str(payload.get("fileId") or "").strip()
        if file_id.isdigit():
            extra_ids.append(file_id)
        file_path = str(payload.get("filePath") or "").strip()
        if file_path:
            texts.append(file_path)
    match = _match_disk_paths(rows, texts)
    if match is not None:
        return match
    resolved = []
    seen_ids = set()
    for file_id in extra_ids + _file_ids_from_texts(texts):
        if file_id in seen_ids:
            continue
        seen_ids.add(file_id)
        path = _storage_path_for_file_id(file_id)
        if path:
            resolved.append(path)
    if resolved:
        match = _match_disk_paths(rows, resolved)
        if match is not None:
            return match
    return _match_share_relative(rows, texts)


def _match_disk_paths(rows, texts):
    for workspace in rows:
        disk_path = (workspace.disk_path or "").rstrip("/")
        relative = _relative_inside(texts, disk_path)
        if relative is None:
            continue
        file_key = hashlib.sha256(relative.encode()).hexdigest()
        return workspace, file_key, relative
    return None


def _onlyoffice_doc_payloads(document_urls):
    payloads = []
    for raw in document_urls:
        parsed = urlsplit(str(raw or ""))
        path = unquote(parsed.path or "").lower()
        if not (
            path.endswith("/apps/onlyoffice/track")
            or path.endswith("/apps/onlyoffice/download")
            or path.endswith("/apps/onlyoffice/callback/track")
            or path.endswith("/apps/onlyoffice/callback/download")
        ):
            continue
        for doc in parse_qs(parsed.query).get("doc") or []:
            payload = _jwt_payload(doc)
            if payload is not None:
                payloads.append(payload)
    return payloads


def _jwt_payload(token):
    parts = str(token or "").split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    padded = parts[1] + ("=" * (-len(parts[1]) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def _file_ids_from_texts(texts):
    found = []
    seen = set()
    for text in texts:
        value = str(text or "").strip()
        ids = []
        if value.isdigit():
            ids.append(value)
        elif value.startswith("/f/") and value[3:].strip("/").isdigit():
            ids.append(value[3:].strip("/"))
        for match in _FILE_ID_IN_TEXT.finditer(value):
            ids.append(next(group for group in match.groups() if group))
        for file_id in ids:
            if file_id not in seen:
                seen.add(file_id)
                found.append(file_id)
    return found


def _storage_path_for_file_id(file_id):
    try:
        from nextcloud_app.api import NextcloudApiClient

        client = NextcloudApiClient()
        if not client.is_configured:
            return ""
        path = client.path_for_file_id(file_id)
    except Exception:
        return ""
    return _normalize_storage_path(path)


def _normalize_storage_path(path):
    value = unquote(str(path or "")).replace("\\", "/").strip()
    if not value:
        return ""
    if value.startswith("/files/"):
        value = value[len("/files") :]
    elif value.startswith("files/"):
        value = "/" + value[len("files/") :]
    if not value.startswith("/"):
        value = "/" + value
    if ".." in value.split("/"):
        return ""
    return value


def _match_share_relative(rows, texts):
    paths = []
    seen = set()
    for text in texts:
        path = _share_relative_path(text)
        if path and path not in seen:
            seen.add(path)
            paths.append(path)
    if not paths:
        return None
    hits = []
    for workspace in rows:
        disk_path = (workspace.disk_path or "").rstrip("/")
        folder = disk_path.rsplit("/", 1)[-1] if disk_path.startswith("/") else ""
        if not folder or ".." in disk_path.split("/"):
            continue
        prefix = "/" + folder
        for path in paths:
            if path == prefix:
                relative = ""
            elif path.startswith(prefix + "/"):
                relative = path[len(prefix) + 1 :]
            else:
                continue
            hits.append((workspace, relative, disk_path))
            break
    if not hits:
        return None
    unique = []
    seen_pk = set()
    for hit in hits:
        if hit[0].pk in seen_pk:
            continue
        seen_pk.add(hit[0].pk)
        unique.append(hit)
    if len(unique) > 1:
        disks = [item[2] for item in unique]
        nested = all(
            all(left == right or left.startswith(right + "/") or right.startswith(left + "/") for right in disks)
            for left in disks
        )
        if not nested:
            return None
        unique.sort(key=lambda item: len(item[2]), reverse=True)
    workspace, relative, disk_path = unique[0]
    reconstructed = disk_path if not relative else disk_path + "/" + relative
    rematch = _match_disk_paths(rows, [reconstructed])
    if rematch is not None:
        return rematch
    file_key = hashlib.sha256(relative.encode()).hexdigest()
    return workspace, file_key, relative


def _share_relative_path(text):
    value = unquote(str(text or "")).replace("\\", "/").strip()
    if not value or "://" in value:
        parsed = urlsplit(str(text or ""))
        value = unquote(parsed.path or "").replace("\\", "/").strip()
        query_paths = []
        for key in ("filePath", "filepath", "path"):
            query_paths.extend(parse_qs(parsed.query).get(key, []))
        for candidate in query_paths:
            path = _share_relative_path(candidate)
            if path:
                return path
    dav_marker = "/remote.php/dav/files/"
    if dav_marker in value:
        rest = value.split(dav_marker, 1)[1]
        value = "/" + rest.split("/", 1)[1] if "/" in rest else ""
    if not value or value.startswith("/f/") or value.startswith("/apps/") or value.startswith("/remote.php/"):
        return ""
    if not value.startswith("/"):
        if "/" not in value:
            return ""
        value = "/" + value
    value = value.split("?", 1)[0].split("#", 1)[0]
    if ".." in value.split("/"):
        return ""
    return value


def _relative_inside(texts, disk_path):
    if not disk_path.startswith("/") or ".." in disk_path.split("/"):
        return None
    for text in texts:
        start = 0
        while True:
            index = text.find(disk_path, start)
            if index < 0:
                break
            end = index + len(disk_path)
            after = text[end] if end < len(text) else "/"
            # disk_path already starts with "/", so that slash is the segment boundary.
            if after in _PATH_AFTER:
                relative = text[end:].lstrip("/\\")
                for stop in ("?", "#", "&"):
                    relative = relative.split(stop, 1)[0]
                return relative
            start = index + 1
    return None


def _url_texts(document_urls):
    seen = set()
    for raw in document_urls:
        candidates = [raw, unquote(raw)]
        parsed = urlsplit(raw)
        if parsed.path:
            candidates.append(unquote(parsed.path))
        for values in parse_qs(parsed.query, keep_blank_values=False).values():
            candidates.extend(unquote(value) for value in values)
        for candidate in candidates:
            if candidate and candidate not in seen:
                seen.add(candidate)
                yield candidate


def _user_from_token(token, salt, max_age):
    data = _loads(token, salt, max_age)
    return _staff_user(data.get("uid"))


def _staff_user(user_id):
    User = get_user_model()
    user = User.objects.filter(pk=user_id, is_active=True, is_staff=True).first()
    if user is None:
        raise OfficeDshError("Сессия плагина недействительна.", 401)
    return user


def _loads(token, salt, max_age):
    if not token:
        raise OfficeDshError("Нет токена.", 401)
    try:
        data = signing.loads(token, salt=salt, max_age=max_age)
    except signing.SignatureExpired as exc:
        raise OfficeDshError("Срок токена истёк.", 401) from exc
    except signing.BadSignature as exc:
        raise OfficeDshError("Токен не принят.", 401) from exc
    if not isinstance(data, dict):
        raise OfficeDshError("Токен не принят.", 401)
    return data
