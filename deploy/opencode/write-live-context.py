#!/usr/bin/env python3
"""Write one live-context snapshot without following symlinks.

The personal container can replace a file in live-context with a symlink.
This helper opens the directory once with O_NOFOLLOW and replaces only a
regular ``<file_key>.md`` entry owned for the OpenCode user.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import tempfile

FILE_KEY = re.compile(r"^[0-9a-f]{64}$")
MAX_BYTES = 2 * 1024 * 1024


def runtime_ids() -> tuple[int, int]:
    if os.environ.get("OPENCODE_LOCAL") == "1" and os.geteuid() != 0:
        return os.getuid(), os.getgid()
    return 1000, 1000


def fail(message: str) -> None:
    raise SystemExit(message)


def write_snapshot(root: str, file_key: str, data: bytes) -> None:
    if not FILE_KEY.fullmatch(file_key or ""):
        fail("file key is invalid")
    if len(data) > MAX_BYTES:
        fail("snapshot is too large")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(root, dir_flags)
    except OSError:
        fail("live-context directory is missing")
    name = file_key + ".md"
    tmp_name = ""
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode):
            fail("live-context directory is missing")
        fd, tmp_name = tempfile.mkstemp(prefix=".live-", dir=root)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(tmp_name, 0o640, follow_symlinks=False)
        uid, gid = runtime_ids()
        try:
            os.chown(tmp_name, uid, gid, follow_symlinks=False)
        except PermissionError:
            if os.environ.get("OPENCODE_LOCAL") == "1" and os.geteuid() != 0:
                fail(f"cannot own snapshot as {uid}:{gid}")
        os.replace(tmp_name, os.path.join(root, name))
        tmp_name = ""
        written = os.lstat(os.path.join(root, name))
        if stat.S_ISLNK(written.st_mode) or not stat.S_ISREG(written.st_mode):
            fail("refusing non-regular snapshot")
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
        os.close(dir_fd)


def main(argv: list[str]) -> None:
    if len(argv) != 3:
        fail("usage: write-live-context.py LIVE_CONTEXT_DIR FILE_KEY")
    write_snapshot(argv[1], argv[2], sys.stdin.buffer.read())


if __name__ == "__main__":
    main(sys.argv)
