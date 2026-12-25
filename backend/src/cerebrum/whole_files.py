"""Writing a file so that a stop halfway leaves the old one or the new one."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
from contextlib import suppress
from pathlib import Path

# The disk can't take the text: writing over the old one would lose both.
_NO_ROOM = {errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EFBIG}


def write_whole(file: Path, content: bytes) -> None:
    """Write `content` to `file`, or to what it links to. Written over the old
    text, a note would be empty when the server is killed, the power goes or the
    disk is full between emptying and filling it. So the new text goes to a
    hidden file beside it, which takes its place once it is on the disk, with
    the owner and permissions of the old one.

    Where that can't be done, the old file is written over after all: when it
    has a second name (a hard link), which would keep the old text, when its
    folder, its owner or the file system doesn't allow it, or when it is mounted
    by itself. A file that can't be written stays as it is.

    One caller at a time for a file. One name for each file, so what a kill
    leaves behind is replaced by the next save."""
    file = file.resolve()
    try:
        # A new file could replace one that is marked read-only.
        opened = os.open(file, os.O_WRONLY)
    except FileNotFoundError:
        old = None
    else:
        old = os.fstat(opened)
        os.close(opened)
    if old is not None and old.st_nlink > 1:
        file.write_bytes(content)
        return
    name = hashlib.sha256(os.fsencode(file.name)).hexdigest()[:12]
    new = file.with_name(f".cerebrum-{name}.tmp")
    try:
        new.unlink(missing_ok=True)
        _write_new(new, content, private=old is not None)
        if old is not None:
            _look_like(new, file, old)
        new.replace(file)
    except OSError as exc:
        with suppress(OSError):
            new.unlink(missing_ok=True)
        if exc.errno in _NO_ROOM:
            raise
        file.write_bytes(content)


def _write_new(new: Path, content: bytes, *, private: bool) -> None:
    """With `private`, nobody else can read the file until it has the
    permissions of the one it is for."""
    mode = 0o600 if private else 0o666
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as out:
        out.write(content)
        out.flush()
        # Else some file systems put the new name on the disk before the text.
        os.fsync(out.fileno())


def _look_like(new: Path, file: Path, old: os.stat_result) -> None:
    """Give `new` the owner, permissions and attributes of `file`, not its time."""
    written = new.stat()
    if (written.st_uid, written.st_gid) != (old.st_uid, old.st_gid):
        os.chown(new, old.st_uid, old.st_gid)
    shutil.copystat(file, new)
    os.utime(new, ns=(written.st_atime_ns, written.st_mtime_ns))
