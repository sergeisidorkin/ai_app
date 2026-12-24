"""OnlyOffice lock registry and audit helpers for nextcloud-mcp-guard."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import unquote

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from checklists_app.models import ProjectWorkspace
from nextcloud_app.models import OnlyOfficeOpenDocument, ProjectAiFileAuditLog

OPEN_DOCUMENT_MESSAGE = (
    "Файл открыт в OnlyOffice; предложите правки в окне плагина "
    "или сохраните новый файл-черновик."
)
DELETE_DENIED_MESSAGE = "Удаление файлов через персональную консоль запрещено."

READ_TOOLS = frozenset(
    {
        "nc_webdav_list_directory",
        "nc_webdav_read_file",
        "nc_webdav_view_image",
        "nc_webdav_download_file",
        "nc_webdav_grep_file",
        "nc_webdav_list_comments",
        "nc_webdav_list_versions",
        "nc_webdav_read_version",
        "nc_webdav_diff_versions",
        "nc_webdav_search_files",
        "nc_webdav_find_by_name",
        "nc_webdav_find_by_type",
        "nc_webdav_list_favorites",
        "nc_webdav_find_by_tag_name",
        "nc_webdav_list_trash",
    }
)
DELETE_TOOLS = frozenset(
    {
        "nc_webdav_delete_resource",
        "nc_webdav_restore_from_trash",
    }
)
MUTATING_TOOLS = frozenset(
    {
        "nc_webdav_write_file",
        "nc_webdav_edit_file",
        "nc_webdav_create_docx",
        "nc_webdav_append_docx",
        "nc_webdav_create_directory",
        "nc_webdav_delete_resource",
        "nc_webdav_move_resource",
        "nc_webdav_copy_resource",
        "nc_webdav_create_comment",
        "nc_webdav_restore_version",
        "nc_webdav_set_version_label",
        "nc_webdav_restore_from_trash",
    }
)
OVERWRITE_TOOLS = frozenset(
    {
        "nc_webdav_write_file",
        "nc_webdav_edit_file",
        "nc_webdav_create_docx",
        "nc_webdav_append_docx",
        "nc_webdav_move_resource",
        "nc_webdav_copy_resource",
        "nc_webdav_restore_version",
        "nc_webdav_set_version_label",
        "nc_webdav_create_comment",
    }
)


def open_document_ttl_seconds() -> int:
    return int(getattr(settings, "ONLYOFFICE_OPEN_DOCUMENT_TTL", 15 * 60) or 15 * 60)


def normalize_nextcloud_path(path: str) -> str:
    value = unquote(str(path or "")).replace("\\", "/").strip()
    if not value:
        return ""
    lowered = value.lower()
    marker = "/remote.php/dav/files/"
    index = lowered.find(marker)
    if index >= 0:
        rest = value[index + len(marker) :]
        parts = rest.split("/", 1)
        value = parts[1] if len(parts) == 2 else ""
    value = value.strip("/")
    parts = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return ""
        parts.append(part)
    return "/".join(parts)


def workspace_file_path(workspace, relative: str) -> str:
    root = normalize_nextcloud_path(getattr(workspace, "disk_path", "") or "")
    rel = normalize_nextcloud_path(relative)
    if root and rel:
        return f"{root}/{rel}"
    return rel or root


def remember_onlyoffice_open(user, workspace, relative: str, file_key: str) -> OnlyOfficeOpenDocument | None:
    path = workspace_file_path(workspace, relative)
    if not path or not file_key:
        return None
    expires_at = timezone.now() + timedelta(seconds=open_document_ttl_seconds())
    row, _created = OnlyOfficeOpenDocument.objects.update_or_create(
        user=user,
        workspace=workspace,
        file_key=file_key,
        defaults={"path": path, "expires_at": expires_at},
    )
    return row


def refresh_onlyoffice_open(user, workspace, file_key: str) -> None:
    if not file_key:
        return
    expires_at = timezone.now() + timedelta(seconds=open_document_ttl_seconds())
    OnlyOfficeOpenDocument.objects.filter(
        user=user,
        workspace=workspace,
        file_key=file_key,
    ).update(expires_at=expires_at, updated_at=timezone.now())


def forget_onlyoffice_open(user, workspace, file_key: str) -> None:
    OnlyOfficeOpenDocument.objects.filter(
        user=user,
        workspace=workspace,
        file_key=file_key,
    ).delete()


def active_open_documents():
    now = timezone.now()
    OnlyOfficeOpenDocument.objects.filter(expires_at__lte=now).delete()
    return OnlyOfficeOpenDocument.objects.filter(expires_at__gt=now)


def find_open_document(path: str) -> OnlyOfficeOpenDocument | None:
    wanted = normalize_nextcloud_path(path)
    if not wanted:
        return None
    for row in active_open_documents().select_related("workspace", "user"):
        stored = normalize_nextcloud_path(row.path)
        if not stored:
            continue
        if stored == wanted or stored.endswith("/" + wanted) or wanted.endswith("/" + stored):
            return row
    return None


def paths_from_tool_arguments(tool_name: str, arguments: dict | None) -> list[str]:
    args = arguments if isinstance(arguments, dict) else {}
    keys = (
        "path",
        "file_path",
        "source_path",
        "destination_path",
        "target_path",
        "directory",
    )
    found = []
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            found.append(value)
    if tool_name == "nc_webdav_create_directory":
        value = args.get("path") or args.get("directory")
        if isinstance(value, str) and value.strip() and value not in found:
            found.append(value)
    return found


def match_workspace_for_path(path: str):
    wanted = normalize_nextcloud_path(path)
    if not wanted:
        return None
    rows = list(ProjectWorkspace.objects.all().only("id", "disk_path"))
    rows.sort(key=lambda row: len(normalize_nextcloud_path(row.disk_path)), reverse=True)
    for workspace in rows:
        root = normalize_nextcloud_path(workspace.disk_path)
        if root and (wanted == root or wanted.startswith(root + "/")):
            return workspace
    return None


def resolve_audit_user(*, user_id=None, username="", nextcloud_user_id=""):
    User = get_user_model()
    if user_id:
        try:
            pk = int(user_id)
        except (TypeError, ValueError):
            pk = 0
        if pk:
            user = User.objects.filter(pk=pk).first()
            if user is not None:
                return user
    hint = str(nextcloud_user_id or username or "").strip()
    if not hint:
        return None
    from nextcloud_app.models import NextcloudUserLink

    link = (
        NextcloudUserLink.objects.select_related("user")
        .filter(nextcloud_user_id=hint)
        .first()
    )
    if link is None:
        link = (
            NextcloudUserLink.objects.select_related("user")
            .filter(nextcloud_username=hint)
            .first()
        )
    if link is not None:
        return link.user
    return User.objects.filter(username=hint).first()


def write_audit_log(
    *,
    tool_name: str,
    status: str,
    path: str = "",
    user=None,
    workspace=None,
    detail: str = "",
) -> ProjectAiFileAuditLog:
    allowed = {choice[0] for choice in ProjectAiFileAuditLog.STATUS_CHOICES}
    if status not in allowed:
        status = ProjectAiFileAuditLog.STATUS_ERROR
    normalized = normalize_nextcloud_path(path)
    if workspace is None and normalized:
        workspace = match_workspace_for_path(normalized)
    return ProjectAiFileAuditLog.objects.create(
        user=user,
        workspace=workspace,
        path=normalized[:2048],
        tool_name=str(tool_name or "")[:128],
        status=status,
        detail=str(detail or "")[:512],
    )


def evaluate_mutating_call(tool_name: str, arguments: dict | None) -> dict:
    name = str(tool_name or "").strip()
    paths = [normalize_nextcloud_path(item) for item in paths_from_tool_arguments(name, arguments)]
    paths = [item for item in paths if item]
    primary = paths[0] if paths else ""
    if name in DELETE_TOOLS or name.startswith("nc_webdav_delete"):
        return {
            "allowed": False,
            "status": ProjectAiFileAuditLog.STATUS_DENIED_POLICY,
            "path": primary,
            "message": DELETE_DENIED_MESSAGE,
        }
    if name not in MUTATING_TOOLS:
        return {
            "allowed": True,
            "status": ProjectAiFileAuditLog.STATUS_ALLOWED,
            "path": primary,
            "message": "",
            "passthrough": True,
        }
    for path in paths:
        opened = find_open_document(path)
        if opened is not None:
            return {
                "allowed": False,
                "status": ProjectAiFileAuditLog.STATUS_BLOCKED_OPEN,
                "path": path,
                "message": OPEN_DOCUMENT_MESSAGE,
                "workspace_id": opened.workspace_id,
            }
    return {
        "allowed": True,
        "status": ProjectAiFileAuditLog.STATUS_ALLOWED,
        "path": primary,
        "message": "",
    }
