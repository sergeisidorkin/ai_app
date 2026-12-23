#!/usr/bin/env python3
"""Update one OpenCode user directory without following symlinks.

The personal container runs as UID 1000 in production and can replace
files in its writable bind mounts with symlinks. This helper is invoked
by opencode-ctl.sh as root. Local non-root mode owns the files as the
developer UID so they match the container user. Creates, writes,
permission changes, and ownership changes stay on the directory entry
itself.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path


def runtime_ids() -> tuple[int, int]:
    if os.environ.get("OPENCODE_LOCAL") == "1" and os.geteuid() != 0:
        return os.getuid(), os.getgid()
    return 1000, 1000


def fail(message: str) -> None:
    raise SystemExit(message)


def lstat(path: Path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def ensure_real_dir(path: Path, mode: int) -> None:
    current = lstat(path)
    if current is not None and (stat.S_ISLNK(current.st_mode) or not stat.S_ISDIR(current.st_mode)):
        os.unlink(path)
        current = None
    if current is None:
        os.mkdir(path, mode)
    current = lstat(path)
    if current is None or stat.S_ISLNK(current.st_mode) or not stat.S_ISDIR(current.st_mode):
        fail(f"refusing non-directory {path}")
    os.chmod(path, mode, follow_symlinks=False)


def replace_regular_file(path: Path, text: str, mode: int) -> None:
    parent = path.parent
    parent_stat = lstat(parent)
    if parent_stat is None or stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        fail(f"refusing to write under {parent}")
    fd, tmp_name = tempfile.mkstemp(prefix=".opencode-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode, follow_symlinks=False)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    written = lstat(path)
    if written is None or not stat.S_ISREG(written.st_mode):
        fail(f"refusing non-regular file {path}")


def read_regular_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return ""
    except OSError:
        return ""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return ""
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def chown_entry(path: Path) -> None:
    uid, gid = runtime_ids()
    try:
        os.chown(path, uid, gid, follow_symlinks=False)
    except PermissionError:
        if os.environ.get("OPENCODE_LOCAL") == "1" and os.geteuid() != 0:
            fail(f"cannot own {path} as {uid}:{gid}")
        pass


def chown_tree(root: Path) -> None:
    chown_entry(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            chown_entry(Path(dirpath) / name)


def prepare_user_dir(dest: Path) -> None:
    parent = dest.parent
    parent_stat = lstat(parent)
    if parent_stat is None:
        os.makedirs(parent, mode=0o755, exist_ok=True)
        parent_stat = lstat(parent)
    if parent_stat is None or stat.S_ISLNK(parent_stat.st_mode) or not stat.S_ISDIR(parent_stat.st_mode):
        fail(f"refusing user parent {parent}")
    ensure_real_dir(dest, 0o700)


def internet_enabled(descriptor: dict) -> bool:
    value = descriptor.get("internet_enabled")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def render_opencode_config(template: Path, allow_internet: bool) -> str:
    payload = json.loads(template.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        fail("opencode.json.template must be an object")
    permissions = payload.get("permissions")
    if not isinstance(permissions, list):
        permissions = []
        payload["permissions"] = permissions
    wanted = "allow" if allow_internet else "deny"
    seen = set()
    for rule in permissions:
        if not isinstance(rule, dict):
            continue
        action = str(rule.get("action") or "")
        if action in {"webfetch", "websearch"}:
            rule["effect"] = wanted
            seen.add(action)
    for action in ("webfetch", "websearch"):
        if action not in seen:
            permissions.append({"action": action, "resource": "*", "effect": wanted})
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def write_user_files(dest: Path, slot: str, template: Path, descriptor: dict) -> None:
    password = str(descriptor.get("opencode_password") or "")
    key = str(descriptor.get("litellm_virtual_key") or "")
    allow_internet = internet_enabled(descriptor)
    if not password or not key:
        fail("opencode_password and litellm_virtual_key are required")
    prepare_user_dir(dest)
    for rel in ("data", "config", "drafts", "live-context", "cache", "local"):
        ensure_real_dir(dest / rel, 0o700)

    replace_regular_file(
        dest / "runtime.env",
        "\n".join(
            [
                f"OPENCODE_PASSWORD={password}",
                f"LITELLM_VIRTUAL_KEY={key}",
                f"OPENCODE_SLOT={slot}",
                f"OPENCODE_INTERNET={'1' if allow_internet else '0'}",
                "",
            ]
        ),
        0o600,
    )
    replace_regular_file(
        dest / "config" / "opencode.json",
        render_opencode_config(template, allow_internet),
        0o600,
    )
    agents = template.with_name("AGENTS.md")
    if agents.is_file():
        replace_regular_file(
            dest / "config" / "AGENTS.md",
            agents.read_text(encoding="utf-8"),
            0o600,
        )
    projects = descriptor.get("projects") or []
    replace_regular_file(
        dest / "mounts.json",
        json.dumps(projects, ensure_ascii=False, indent=2) + "\n",
        0o600,
    )
    last_active = dest / "last_active"
    current = lstat(last_active)
    if current is None or not stat.S_ISREG(current.st_mode):
        if current is not None:
            if stat.S_ISDIR(current.st_mode) and not stat.S_ISLNK(current.st_mode):
                fail(f"refusing directory {last_active}")
            os.unlink(last_active)
        replace_regular_file(last_active, f"{int(time.time())}\n", 0o600)
    os.chmod(dest, 0o700, follow_symlinks=False)
    chown_tree(dest)


def touch_user(dest: Path) -> None:
    prepare_user_dir(dest)
    replace_regular_file(dest / "last_active", f"{int(time.time())}\n", 0o600)
    chown_entry(dest)
    chown_entry(dest / "last_active")


def read_value(path: Path, wanted: str) -> str:
    for raw in read_regular_file(path).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == wanted:
            return value
    return ""


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        fail("usage: write-user-files.py write|touch|read-value|read-last-active ...")
    command = argv[1]
    if command == "write":
        if len(argv) != 5:
            fail("usage: write-user-files.py write DEST SLOT TEMPLATE")
        raw = sys.stdin.read()
        try:
            descriptor = json.loads(raw)
        except json.JSONDecodeError as exc:
            fail(f"stdin is not valid JSON: {exc}")
        if not isinstance(descriptor, dict):
            fail("stdin JSON must be an object")
        write_user_files(Path(argv[2]), argv[3], Path(argv[4]), descriptor)
        return
    if command == "touch":
        if len(argv) != 3:
            fail("usage: write-user-files.py touch DEST")
        touch_user(Path(argv[2]))
        return
    if command == "read-value":
        if len(argv) != 4:
            fail("usage: write-user-files.py read-value FILE KEY")
        value = read_value(Path(argv[2]), argv[3])
        if value:
            print(value)
        return
    if command == "read-last-active":
        if len(argv) != 3:
            fail("usage: write-user-files.py read-last-active FILE")
        text = read_regular_file(Path(argv[2])).strip()
        if text:
            print(text)
        return
    fail(f"unknown command {command}")


if __name__ == "__main__":
    main(sys.argv)
