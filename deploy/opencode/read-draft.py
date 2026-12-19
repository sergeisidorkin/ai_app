#!/usr/bin/env python3
"""Read one draft file without following symlinks.

The personal container can replace a draft with a symlink between a
pathname check and a later open. This helper opens the drafts directory
and the file once with O_NOFOLLOW, then reads from that descriptor.
"""

from __future__ import annotations

import os
import stat
import sys


def fail(message: str) -> None:
    raise SystemExit(message)


def read_draft(root: str, name: str) -> bytes:
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\n" in name:
        fail("draft name is invalid")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(root, dir_flags)
    except OSError:
        fail("draft not found")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(name, flags, dir_fd=dir_fd)
        except OSError:
            fail("draft not found")
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                fail("draft not found")
            chunks = []
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def main(argv: list[str]) -> None:
    if len(argv) != 3:
        fail("usage: read-draft.py DRAFTS_DIR NAME")
    data = read_draft(argv[1], argv[2])
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main(sys.argv)
