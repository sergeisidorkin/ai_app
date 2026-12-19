"""Allowed project mounts for a personal console."""

from __future__ import annotations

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
