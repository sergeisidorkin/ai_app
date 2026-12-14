"""Mirror one Nextcloud project folder into the local DSH project-mounts tree.

Production mounts that folder with ``deploy/dsh/mount-project-webdav.sh``
(davfs, root). This command is the local stand-in: it copies the folder from
the local Nextcloud data directory, and downloads it over WebDAV only when
that directory is missing and the Nextcloud address is loopback.
"""

from __future__ import annotations

import base64
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

DAV = "{DAV:}"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_REPO_ROOT = Path(__file__).resolve().parents[1]


class LocalMountError(RuntimeError):
    pass


def _fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def _loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def _nextcloud_base() -> str:
    raw = (
        os.environ.get("NEXTCLOUD_INTERNAL_BASE_URL", "")
        or os.environ.get("NEXTCLOUD_PROVISIONING_BASE_URL", "")
        or os.environ.get("NEXTCLOUD_BASE_URL", "")
    ).strip()
    return raw.rstrip("/")


def _validate(token: str, disk_path: str) -> None:
    if len(token) != 32 or any(char not in "0123456789abcdef" for char in token):
        raise LocalMountError("mount token must be 32 hex characters")
    if not disk_path.startswith("/") or ".." in disk_path.split("/"):
        raise LocalMountError("disk path must be absolute and stay inside one tree")


def _clear_directory(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for child in dest.iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
        else:
            shutil.rmtree(child)


def _copy_tree(source: Path, dest: Path) -> None:
    _clear_directory(dest)
    shutil.copytree(source, dest, dirs_exist_ok=True)


def mirror_from_disk(token: str, disk_path: str, *, data_dir: Path, username: str, host_root: Path) -> bool:
    relative = disk_path.strip("/")
    source = data_dir / username / "files" / relative
    if not source.is_dir():
        return False
    dest = host_root / token
    _copy_tree(source, dest)
    return True


def _auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def _propfind(url: str, authorization: str):
    body = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
    )
    request = Request(url, data=body, method="PROPFIND")
    request.add_header("Depth", "1")
    request.add_header("Content-Type", "application/xml")
    request.add_header("Authorization", authorization)
    with urlopen(request, timeout=30) as response:
        payload = response.read()
    return ET.fromstring(payload)


def _href_path(href: str) -> str:
    path = unquote(urlparse(href).path or href)
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or "/"


def _child_name(parent_path: str, href: str) -> str:
    path = _href_path(href)
    prefix = parent_path.rstrip("/")
    if path == prefix:
        return ""
    if not path.startswith(prefix + "/"):
        raise LocalMountError("WebDAV вернул путь вне папки проекта.")
    name = path[len(prefix) + 1 :]
    if not name or "/" in name or name in {".", ".."}:
        raise LocalMountError("WebDAV вернул недопустимое имя файла.")
    return name


def _download_tree(url: str, parent_path: str, dest: Path, authorization: str) -> None:
    root = _propfind(url, authorization)
    for node in root.findall(f"{DAV}response"):
        href = node.findtext(f"{DAV}href") or ""
        name = _child_name(parent_path, href)
        if not name:
            continue
        resource_type = node.find(f".//{DAV}resourcetype")
        is_collection = resource_type is not None and resource_type.find(f"{DAV}collection") is not None
        child = dest / name
        if is_collection:
            child.mkdir(parents=True, exist_ok=True)
            child_url = url.rstrip("/") + "/" + quote(name, safe="")
            _download_tree(child_url, parent_path.rstrip("/") + "/" + name, child, authorization)
            continue
        request = Request(url.rstrip("/") + "/" + quote(name, safe=""))
        request.add_header("Authorization", authorization)
        with urlopen(request, timeout=60) as response:
            child.write_bytes(response.read())


def mirror_from_webdav(
    token: str,
    disk_path: str,
    *,
    base_url: str,
    username: str,
    password: str,
    host_root: Path,
) -> None:
    if not _loopback(base_url):
        raise LocalMountError("Локальное монтирование читает только Nextcloud на 127.0.0.1.")
    if not username or not password:
        raise LocalMountError("Nextcloud WebDAV credentials are empty")
    encoded_user = quote(username, safe="")
    encoded_path = quote(disk_path.strip("/"), safe="/")
    url = f"{base_url.rstrip('/')}/remote.php/dav/files/{encoded_user}/{encoded_path}"
    parent_path = f"/remote.php/dav/files/{encoded_user}/{disk_path.strip('/')}"
    dest = host_root / token
    _clear_directory(dest)
    try:
        _download_tree(url, parent_path, dest, _auth_header(username, password))
    except LocalMountError:
        raise
    except Exception as exc:
        raise LocalMountError(f"Не удалось скачать папку проекта из локального Nextcloud: {exc}") from exc


def mount_local_project(token: str, disk_path: str) -> str:
    _validate(token, disk_path)
    username = (os.environ.get("NEXTCLOUD_PROVISIONING_USERNAME") or "").strip()
    if not username:
        raise LocalMountError("Nextcloud WebDAV credentials are empty")
    data_dir = Path(
        os.environ.get("NEXTCLOUD_LOCAL_DATA_DIR")
        or (_REPO_ROOT / "deploy" / "nextcloud" / "local-data" / "data")
    )
    host_root = Path(
        os.environ.get("DSH_PROJECT_MOUNTS_HOST")
        or (_REPO_ROOT / "deploy" / "dsh" / "data" / "project-mounts")
    )
    container_root = (
        os.environ.get("DSH_PROJECT_MOUNTS_CONTAINER") or "/mnt/dsh-projects"
    ).rstrip("/")
    host_root.mkdir(parents=True, exist_ok=True)
    copied = False
    try:
        copied = mirror_from_disk(
            token,
            disk_path,
            data_dir=data_dir,
            username=username,
            host_root=host_root,
        )
    except PermissionError:
        copied = False
    if not copied:
        mirror_from_webdav(
            token,
            disk_path,
            base_url=_nextcloud_base(),
            username=username,
            password=(os.environ.get("NEXTCLOUD_PROVISIONING_TOKEN") or "").strip(),
            host_root=host_root,
        )
    return f"{container_root}/{token}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3 or args[0] != "mount":
        _fail("usage: mount-project-local.sh mount <token> <disk-path>")
    try:
        cwd = mount_local_project(args[1], args[2])
    except LocalMountError as exc:
        _fail(str(exc))
    print(f"CONTAINER_CWD={cwd}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
