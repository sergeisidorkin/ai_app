"""Copy one Nextcloud project folder into the local OpenCode read-only tree.

Production mounts that folder with ``deploy/opencode/mount-project-ro.sh``
(davfs, root). This command is the local stand-in: it copies from the local
Nextcloud data directory, or downloads over WebDAV when that directory is
missing and the Nextcloud address is loopback. It never writes files back.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from urllib.parse import quote

from projects_app.local_dsh_mount import (
    LocalMountError,
    _auth_header,
    _clear_directory,
    _download_tree,
    _loopback,
    _nextcloud_base,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def _validate(project_id: str, disk_path: str) -> None:
    if not project_id.isdigit() or project_id.startswith("0"):
        raise LocalMountError("project_id must be a positive integer")
    if not disk_path.startswith("/") or ".." in disk_path.split("/"):
        raise LocalMountError("disk path must be absolute and stay inside one tree")


def _make_readable(root: Path) -> None:
    if not root.exists():
        return
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode
        if path.is_dir():
            path.chmod(mode | 0o555)
        else:
            path.chmod((mode | 0o444) & ~0o222)


def _copy_from_disk(source: Path, dest: Path) -> bool:
    if not source.is_dir():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        _clear_directory(dest)
    else:
        dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, dirs_exist_ok=True, symlinks=False)
    return True


def _copy_from_webdav(disk_path: str, dest: Path) -> None:
    base_url = _nextcloud_base()
    username = (os.environ.get("NEXTCLOUD_PROVISIONING_USERNAME") or "").strip()
    password = (os.environ.get("NEXTCLOUD_PROVISIONING_TOKEN") or "").strip()
    if not _loopback(base_url):
        raise LocalMountError("Локальное монтирование читает только Nextcloud на 127.0.0.1.")
    if not username or not password:
        raise LocalMountError("Nextcloud WebDAV credentials are empty")
    encoded_user = quote(username, safe="")
    encoded_path = quote(disk_path.strip("/"), safe="/")
    url = f"{base_url.rstrip('/')}/remote.php/dav/files/{encoded_user}/{encoded_path}"
    parent_path = f"/remote.php/dav/files/{encoded_user}/{disk_path.strip('/')}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        _clear_directory(dest)
    else:
        dest.mkdir(parents=True, exist_ok=True)
    try:
        _download_tree(url, parent_path, dest, _auth_header(username, password))
    except LocalMountError:
        raise
    except Exception as exc:
        raise LocalMountError(f"Не удалось скачать папку проекта из локального Nextcloud: {exc}") from exc


def mount_local_project_ro(project_id: str, disk_path: str) -> str:
    _validate(project_id, disk_path)
    username = (os.environ.get("NEXTCLOUD_PROVISIONING_USERNAME") or "").strip()
    if not username:
        raise LocalMountError("Nextcloud WebDAV credentials are empty")
    data_dir = Path(
        os.environ.get("NEXTCLOUD_LOCAL_DATA_DIR")
        or (_REPO_ROOT / "deploy" / "nextcloud" / "local-data" / "data")
    )
    host_root = Path(
        os.environ.get("OPENCODE_PROJECT_MOUNTS_HOST")
        or (_REPO_ROOT / "deploy" / "opencode" / "data" / "project-mounts-ro")
    )
    host_root.mkdir(parents=True, exist_ok=True)
    dest = host_root / project_id
    source = data_dir / username / "files" / disk_path.strip("/")
    copied = False
    try:
        copied = _copy_from_disk(source, dest)
    except PermissionError:
        copied = False
    if not copied:
        _copy_from_webdav(disk_path, dest)
    _make_readable(dest)
    return str(dest)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3 or args[0] != "mount":
        _fail("usage: mount-project-local-ro.sh mount <project_id> <disk-path>")
    try:
        host_mount = mount_local_project_ro(args[1], args[2])
    except LocalMountError as exc:
        _fail(str(exc))
    print(f"HOST_MOUNT={host_mount}")
    print("MOUNT_MODE=ro")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
