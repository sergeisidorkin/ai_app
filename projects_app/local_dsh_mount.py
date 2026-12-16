"""Mirror one Nextcloud project folder into the local DSH project-mounts tree.

Production mounts that folder with ``deploy/dsh/mount-project-webdav.sh``
(davfs, root). This command is the local stand-in: it copies the folder from
the local Nextcloud data directory, and downloads it over WebDAV only when
that directory is missing and the Nextcloud address is loopback.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _index_files(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        found[path.relative_to(root).as_posix()] = _sha256(path)
    return found


def _baseline_path(host_root: Path, token: str) -> Path:
    return host_root.parent / ".dsh-sync" / f"{token}.json"


def _load_baseline(path: Path) -> dict[str, str] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, dict):
        return None
    return {str(name): str(digest) for name, digest in files.items()}


def _save_baseline(path: Path, files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"files": files}, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(path)


def _reserved_names(source: Path, plan: list[tuple[str, str]]) -> set[str]:
    """Names a conflict copy must not reuse.

    A pending deletion stays reserved until that action runs, otherwise the
    copy can land on the path and the later delete removes it. Directories and
    symlinks are reserved too: writing a file there would replace or follow them.
    """
    reserved: set[str] = set()
    if source.is_dir():
        for path in source.rglob("*"):
            reserved.add(path.relative_to(source).as_posix())
    for action, rel in plan:
        if action == "put":
            reserved.add(rel)
    return reserved


def _claim_rel(reserved: set[str], rel: str) -> str:
    path = PurePosixPath(rel)
    suffix = path.suffix
    stem = path.stem if suffix else path.name
    parent = path.parent
    number = 1
    while True:
        marker = "конфликт DSH" if number == 1 else f"конфликт DSH {number}"
        candidate = f"{stem} ({marker}){suffix}"
        relative = candidate if str(parent) == "." else f"{parent.as_posix()}/{candidate}"
        if relative not in reserved:
            reserved.add(relative)
            return relative
        number += 1


def _claim_report(reserved: set[str]) -> str:
    number = 1
    while True:
        name = "КОНФЛИКТ.txt" if number == 1 else f"КОНФЛИКТ ({number}).txt"
        if name not in reserved:
            reserved.add(name)
            return name
        number += 1


def _plan_local_changes(dest: Path, baseline: dict[str, str], remote: dict[str, str]) -> list[tuple[str, str]]:
    """Return put/delete/conflict actions for files the assistant changed since the last sync.

    A missing baseline means this tree was never synced by this rule. Nothing is
    sent back: an old copy must not overwrite a newer Nextcloud file or restore
    one that Nextcloud has already deleted.
    """
    if baseline is None:
        return []
    local = _index_files(dest)
    plan: list[tuple[str, str]] = []
    for rel in sorted(set(baseline) | set(local) | set(remote)):
        base = baseline.get(rel)
        local_hash = local.get(rel)
        remote_hash = remote.get(rel)
        if local_hash == base:
            continue
        if remote_hash != base and local_hash != remote_hash:
            plan.append(("conflict", rel))
            continue
        plan.append(("delete" if local_hash is None else "put", rel))
    return plan


def _apply_plan(source: Path, dest: Path, plan: list[tuple[str, str]]) -> list[str]:
    reserved = _reserved_names(source, plan)
    conflict_copies: dict[str, str] = {}
    for action, rel in plan:
        if action != "conflict":
            continue
        origin = dest / rel
        if origin.is_file() and not origin.is_symlink():
            conflict_copies[rel] = _claim_rel(reserved, rel)
    report_name = _claim_report(reserved) if any(action == "conflict" for action, _rel in plan) else ""
    conflicts: list[str] = []
    for action, rel in plan:
        if action == "put":
            target = source / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest / rel, target)
            continue
        if action == "delete":
            target = source / rel
            if target.is_file() and not target.is_symlink():
                target.unlink()
            continue
        conflicts.append(rel)
        kept_rel = conflict_copies.get(rel)
        if kept_rel:
            kept = source / kept_rel
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest / rel, kept)
    if conflicts:
        lines = [
            "Эти файлы изменены и в папке ассистента, и в Nextcloud.",
            "Версия Nextcloud оставлена на месте. Версия ассистента, если она была, сохранена рядом: в имени есть «конфликт DSH».",
            "",
        ]
        lines.extend(conflicts)
        (source / report_name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return conflicts


def _publish(source: Path, dest: Path) -> None:
    _clear_directory(dest)
    if source.is_dir():
        shutil.copytree(source, dest, dirs_exist_ok=True)


def _conflict_message(conflicts: list[str]) -> str:
    names = ", ".join(f"«{rel}»" for rel in conflicts)
    return (
        f"Конфликт с Nextcloud: {names}. "
        "Версия Nextcloud оставлена, версия ассистента сохранена рядом с пометкой «конфликт DSH»."
    )


def prepare_sync(source: Path, dest: Path, manifest_path: Path) -> tuple[list[str], list[str], list[str]]:
    """Fold assistant edits into source without replacing dest yet.

    Returns conflict paths, files changed in source, and files removed from source.
    """
    baseline = _load_baseline(manifest_path)
    before = _index_files(source)
    plan = _plan_local_changes(dest, baseline, before)
    conflicts = _apply_plan(source, dest, plan)
    after = _index_files(source)
    uploads = [rel for rel, digest in after.items() if before.get(rel) != digest]
    deletes = [rel for rel in before if rel not in after]
    return conflicts, uploads, deletes


def finish_sync(source: Path, dest: Path, manifest_path: Path) -> None:
    _publish(source, dest)
    _save_baseline(manifest_path, _index_files(dest))


def mirror_from_disk(token: str, disk_path: str, *, data_dir: Path, username: str, host_root: Path) -> bool:
    relative = disk_path.strip("/")
    source = data_dir / username / "files" / relative
    if not source.is_dir():
        return False
    dest = host_root / token
    manifest_path = _baseline_path(host_root, token)
    conflicts, _uploads, _deletes = prepare_sync(source, dest, manifest_path)
    finish_sync(source, dest, manifest_path)
    if conflicts:
        raise LocalMountError(_conflict_message(conflicts))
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


def _file_url(root_url: str, rel: str) -> str:
    parts = [quote(part, safe="") for part in PurePosixPath(rel).parts]
    return root_url.rstrip("/") + "/" + "/".join(parts)


def _ensure_webdav_parents(root_url: str, rel: str, authorization: str) -> None:
    parent = PurePosixPath(rel).parent
    built: list[str] = []
    for part in parent.parts:
        built.append(part)
        _mkcol(root_url.rstrip("/") + "/" + "/".join(quote(item, safe="") for item in built), authorization)


def _delete_file(url: str, authorization: str) -> None:
    request = Request(url, method="DELETE")
    request.add_header("Authorization", authorization)
    status = _dav_status(request)
    if status not in {200, 204, 404}:
        raise LocalMountError(f"Не удалось удалить файл в локальном Nextcloud ({status}).")


def _push_webdav_delta(
    root_url: str,
    source: Path,
    uploads: list[str],
    deletes: list[str],
    authorization: str,
) -> None:
    for rel in deletes:
        _delete_file(_file_url(root_url, rel), authorization)
    for rel in uploads:
        file_path = source / rel
        if not file_path.is_file() or file_path.is_symlink():
            continue
        _ensure_webdav_parents(root_url, rel, authorization)
        _put_file(_file_url(root_url, rel), file_path.read_bytes(), authorization)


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
    staging = Path(tempfile.mkdtemp(prefix="dsh-sync-"))
    try:
        manifest_path = _baseline_path(host_root, token)
        try:
            _download_tree(url, parent_path, staging, authorization)
            conflicts, uploads, deletes = prepare_sync(staging, dest, manifest_path)
            _push_webdav_delta(url, staging, uploads, deletes, authorization)
            finish_sync(staging, dest, manifest_path)
        except LocalMountError:
            raise
        except Exception as exc:
            raise LocalMountError(f"Не удалось скачать папку проекта из локального Nextcloud: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if conflicts:
        raise LocalMountError(_conflict_message(conflicts))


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
