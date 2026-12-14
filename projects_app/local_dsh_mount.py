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
from urllib.error import HTTPError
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


def _same_file(left: Path, right: Path) -> bool:
    left_stat = left.stat()
    right_stat = right.stat()
    return left_stat.st_size == right_stat.st_size and left_stat.st_mtime_ns == right_stat.st_mtime_ns


def _write_back(dest: Path, source: Path) -> None:
    """Copy DSH edits into the Nextcloud folder before that folder replaces dest.

    A later chat turn mounts the workspace again. The production davfs mount
    keeps those writes. This copy has to put them back first, or the refresh
    deletes files created in the token directory and restores older copies.
    """
    if not dest.is_dir():
        return
    source.mkdir(parents=True, exist_ok=True)
    for path in dest.rglob("*"):
        if path.is_symlink():
            continue
        target = source / path.relative_to(dest)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not path.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and _same_file(path, target):
            continue
        shutil.copy2(path, target)


def _copy_tree(source: Path, dest: Path) -> None:
    _write_back(dest, source)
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


def _dav_status(request: Request) -> int:
    try:
        with urlopen(request, timeout=60) as response:
            response.read()
            return response.status
    except HTTPError as exc:
        exc.read()
        return exc.code


def _mkcol(url: str, authorization: str) -> None:
    request = Request(url, method="MKCOL")
    request.add_header("Authorization", authorization)
    status = _dav_status(request)
    if status not in {201, 405}:
        raise LocalMountError(f"Не удалось создать папку в локальном Nextcloud ({status}).")


def _put_file(url: str, payload: bytes, authorization: str) -> None:
    request = Request(url, data=payload, method="PUT")
    request.add_header("Authorization", authorization)
    request.add_header("Content-Type", "application/octet-stream")
    status = _dav_status(request)
    if status not in {200, 201, 204}:
        raise LocalMountError(f"Не удалось записать файл в локальный Nextcloud ({status}).")


def _upload_tree(url: str, dest: Path, authorization: str) -> None:
    if not dest.is_dir():
        return
    paths = sorted(
        (path for path in dest.rglob("*") if not path.is_symlink()),
        key=lambda path: len(path.parts),
    )
    for path in paths:
        child_url = url.rstrip("/") + "/" + quote(path.relative_to(dest).as_posix(), safe="/")
        if path.is_dir():
            _mkcol(child_url, authorization)
            continue
        if path.is_file():
            _put_file(child_url, path.read_bytes(), authorization)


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
    authorization = _auth_header(username, password)
    try:
        _upload_tree(url, dest, authorization)
        _clear_directory(dest)
        _download_tree(url, parent_path, dest, authorization)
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
