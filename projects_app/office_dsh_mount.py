"""WebDAV mount of one new project workspace into the DSH container."""

from __future__ import annotations

import secrets
import subprocess
from dataclasses import dataclass

from django.conf import settings


class MountError(RuntimeError):
    pass


@dataclass(frozen=True)
class MountResult:
    ok: bool
    message: str


def _script_path():
    return (getattr(settings, "OFFICE_DSH_MOUNT_SCRIPT", "") or "").strip()


def _command(token, disk_path):
    script = _script_path()
    if not script:
        raise MountError("Не задан OFFICE_DSH_MOUNT_SCRIPT.")
    command = [script, "mount", token, disk_path]
    env_file = (getattr(settings, "OFFICE_DSH_ENV_FILE", "") or "").strip()
    if env_file:
        command.append(env_file)
    if getattr(settings, "OFFICE_DSH_MOUNT_SUDO", True):
        command = ["sudo", "-n", *command]
    return command


def _parse_cwd(stdout):
    for line in (stdout or "").splitlines():
        if line.startswith("CONTAINER_CWD="):
            return line.split("=", 1)[1].strip()
    return ""


def attach_project_workspace_to_dsh(workspace, *, preserve_on_failure=False):
    """Mount workspace.disk_path and mark the row ready. Does not touch older rows unless called.

    A later turn calls this again. davfs mounts do not survive a reboot, while
    dsh_ready stays true. The script is idempotent when the mount is already
    present and recreates it when the mountpoint is empty. preserve_on_failure
    leaves the stored root in place so the next turn can try again.
    """

    def fail(message, *, clear_cwd=False):
        if preserve_on_failure and workspace.dsh_ready:
            return MountResult(False, message)
        workspace.dsh_ready = False
        fields = ["dsh_ready"]
        if clear_cwd:
            workspace.dsh_cwd = ""
            fields.append("dsh_cwd")
        workspace.save(update_fields=fields)
        return MountResult(False, message)

    disk_path = (workspace.disk_path or "").strip()
    if not disk_path.startswith("/") or ".." in disk_path.split("/"):
        return fail("Путь рабочего пространства не годится для монтирования.")

    token = (workspace.dsh_mount_token or "").strip()
    if len(token) != 32:
        token = secrets.token_hex(16)
        workspace.dsh_mount_token = token
        workspace.save(update_fields=["dsh_mount_token"])

    try:
        command = _command(token, disk_path)
    except MountError as exc:
        return fail(str(exc))

    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return fail(f"Не удалось запустить монтирование: {exc}")

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"скрипт завершился с кодом {completed.returncode}"
        return fail(message, clear_cwd=True)

    cwd = _parse_cwd(completed.stdout)
    if not cwd:
        root = (getattr(settings, "OFFICE_DSH_CONTAINER_MOUNT_ROOT", "") or "/mnt/dsh-projects").rstrip("/")
        cwd = f"{root}/{token}"
    workspace.dsh_cwd = cwd
    workspace.dsh_ready = True
    workspace.save(update_fields=["dsh_cwd", "dsh_ready"])
    return MountResult(True, cwd)
