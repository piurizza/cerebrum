"""One writer at a time for each note file, in every process of the server.

Every change to a note (saving, moving, deleting, relinking) reads a file and then
writes it, or takes several steps. Two at once could each read the old text, and the
second write would silently undo the first. So each is done inside `file_lock`. Changes
to different notes don't wait for each other.

Two locks make one: a `threading.Lock` for each path, for the threads of this process,
and then a lock of the operating system for the other processes. For those, `share`
opens one empty file that all of them have, and a path is one byte of it, far beyond its
end. The system drops what a process held when it ends, however it ends.

**Callers must pass an already-`resolve_note_path`-resolved `Path`.** Two spellings of
one file are two locks, and nothing says so.
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import struct
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = {}
_registry_lock = threading.Lock()

# These belong to the opened file, not to the process: the older kind also refuses a
# wait that it takes for a deadlock, which between processes with many threads it often
# isn't. Only Linux has them. Elsewhere one process has to be enough. The number is
# Linux's `F_OFD_SETLKW`, which many builds of Python don't name.
_WAIT_FOR = 38 if sys.platform == "linux" else None
# `F_OFD_SETLK`, which doesn't wait, and `F_OFD_GETLK`, which only asks.
_TRY_FOR, _ASK_FOR = 37, 36
# `struct flock`: type, where to count from, first byte, how many, and no process.
_FLOCK = struct.Struct("@hhqqi4x")
_BYTES = 2**62


class _Opened:
    """The opened file. Closed once `unshare` was called and nobody holds a lock."""

    def __init__(self, file: Path) -> None:
        self._number = os.open(file, os.O_RDWR | os.O_CREAT, 0o600)

    def __del__(self) -> None:
        if hasattr(self, "_number"):
            os.close(self._number)

    def lock(self, byte: int) -> None:
        self._set(byte, fcntl.F_WRLCK)

    def unlock(self, byte: int) -> None:
        self._set(byte, fcntl.F_UNLCK)

    def try_lock(self, byte: int) -> bool:
        flock = _FLOCK.pack(fcntl.F_WRLCK, os.SEEK_SET, byte, 1, 0)
        try:
            fcntl.fcntl(self._number, _TRY_FOR, flock)
        except (BlockingIOError, PermissionError):
            return False
        return True

    def is_locked_elsewhere(self, byte: int) -> bool:
        flock = _FLOCK.pack(fcntl.F_WRLCK, os.SEEK_SET, byte, 1, 0)
        kind = _FLOCK.unpack(fcntl.fcntl(self._number, _ASK_FOR, flock))[0]
        return bool(kind != fcntl.F_UNLCK)

    def _set(self, byte: int, kind: int) -> None:
        assert _WAIT_FOR is not None  # noqa: S101
        flock = _FLOCK.pack(kind, os.SEEK_SET, byte, 1, 0)
        fcntl.fcntl(self._number, _WAIT_FOR, flock)


class _Shared:
    """The file that this process shares with the others, once `share` opened it."""

    file: _Opened | None = None
    flags: set[str] = set()


def share(file: Path) -> bool:
    """From now on also keep out other processes that share `file`, until `unshare`.
    Whether that works here: not without Linux, on some network disks, or in a folder
    where the server may not write."""
    unshare()
    if _WAIT_FOR is None:
        return False
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        opened = _Opened(file)
        # The last byte a path can be: some disks only take smaller numbers.
        opened.lock(_BYTES - 1)
        opened.unlock(_BYTES - 1)
    except OSError as exc:
        logger.warning(
            "%s can't be locked (%s), so only one server process can use the notes",
            file,
            exc.strerror,
        )
        return False
    _Shared.file = opened
    return True


def unshare() -> None:
    _Shared.file = None
    _Shared.flags = set()


def raise_flag(name: str) -> bool:
    """Tell the other processes something about this one, until `lower_flag` or its
    end. False when another has the flag."""
    opened = _Shared.file
    if opened is not None and not opened.try_lock(_byte_of(f"flag {name}")):
        return False
    _Shared.flags.add(name)
    return True


def lower_flag(name: str) -> None:
    opened = _Shared.file
    if name in _Shared.flags:
        _Shared.flags.discard(name)
        if opened is not None:
            opened.unlock(_byte_of(f"flag {name}"))


def is_flagged(name: str) -> bool:
    """Whether this process or another raised it."""
    opened = _Shared.file
    return name in _Shared.flags or (
        opened is not None and opened.is_locked_elsewhere(_byte_of(f"flag {name}"))
    )


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Keep out every other caller that locks the same (already-resolved) `Path`.
    Not to be entered again inside itself."""
    if not path.is_absolute():
        # Cheap, partial guard for the resolved-path contract above: a relative
        # path is always a misuse. An unresolved link still slips through.
        raise ValueError(f"file_lock requires an already-resolved Path, got {path!r}")
    with named_lock(str(path)):
        yield


@contextmanager
def named_lock(name: str) -> Iterator[None]:
    """The same for something that is no file. Its name must not look like a path."""
    with _registry_lock:
        lock = _locks.setdefault(name, threading.Lock())
    with lock:
        opened = _Shared.file
        if opened is None:
            yield
            return
        byte = _byte_of(name)
        opened.lock(byte)
        try:
            yield
        finally:
            opened.unlock(byte)


def _byte_of(name: str) -> int:
    """So many that two names won't have the same."""
    digest = hashlib.blake2b(os.fsencode(name), digest_size=8).digest()
    return int.from_bytes(digest, "big") % _BYTES
