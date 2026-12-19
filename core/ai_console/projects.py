"""Allowed project mounts for a personal console."""

from __future__ import annotations

import hashlib
import json

from checklists_app.models import ProjectWorkspace
from projects_app.office_dsh import user_can_use_workspace


def project_mount_name(workspace) -> str:
    project = workspace.project
    code = str(getattr(project, "short_uid", "") or "").strip()
    name = str(getattr(project, "name", "") or "").strip()
    label = " ".join(part for part in (code, name) if part).strip()
    return label or f"project-{workspace.project_id}"


def allowed_project_descriptors(user) -> list[dict]:
    rows = ProjectWorkspace.objects.select_related("project", "created_by").order_by("project_id")
    allowed = []
    for workspace in rows:
        disk_path = str(workspace.disk_path or "").strip()
        if not disk_path.startswith("/") or ".." in disk_path:
            continue
        if not user_can_use_workspace(user, workspace):
            continue
        allowed.append(
            {
                "id": int(workspace.project_id),
                "disk_path": disk_path,
                "name": project_mount_name(workspace),
            }
        )
    return allowed


def projects_digest(projects) -> str:
    normalized = []
    for item in projects or []:
        normalized.append(
            {
                "id": int(item["id"]),
                "disk_path": str(item.get("disk_path") or ""),
                "name": str(item.get("name") or ""),
            }
        )
    normalized.sort(key=lambda item: item["id"])
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
