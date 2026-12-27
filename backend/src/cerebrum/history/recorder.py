"""Notes every change to a note file in its vault's history, called by the
code that writes the file, under that file's lock (`notes/file_lock.py`). That
keeps the order and the authors right when two callers save one note at the
same moment."""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import psycopg

from cerebrum.database.pool import Pool
from cerebrum.history.versions import Change, VaultHistory
from cerebrum.notes.wikilinks import is_hidden_path

logger = logging.getLogger(__name__)

_current: ContextVar[Change | None] = ContextVar("history_change", default=None)

# The vaults that have a history, by resolved folder. Replaced, never changed.
_histories: dict[Path, VaultHistory] = {}
# Those that could not get one, and when to try again.
_failed: dict[Path, float] = {}
RETRY_SECONDS = 60
_registry_lock = threading.Lock()


def history_of(root: Path) -> VaultHistory | None:
    return _histories.get(root.resolve()) if _histories else None


def has_failed(root: Path) -> bool:
    """Whether the vault at `root` should have a history and could not get one."""
    return root.resolve() in _failed


def attach(root: Path, vault: str, pool: Pool, old_file: Path | None = None) -> None:
    """Record the changes to the vault at `root`, which goes by `vault`, from now on.
    `old_file` is the history it had in 0.10. Never raises: when that is damaged,
    the vault is served without a history."""
    global _histories  # pylint: disable=global-statement
    with _registry_lock:
        again = _failed.get(root.resolve(), 0)
        if root.resolve() in _histories or time.monotonic() < again:
            return
        try:
            history = VaultHistory(root, vault, pool, old_file)
        except Exception as exc:  # noqa: BLE001 -- the notes matter more
            # A database that is gone or a locked file passes. A damaged one doesn't.
            passes = isinstance(
                exc.__cause__ or exc,
                (OSError, psycopg.OperationalError, sqlite3.OperationalError),
            )
            _failed[root.resolve()] = (
                time.monotonic() + RETRY_SECONDS if passes else math.inf
            )
            logger.error("no history is kept for the vault at %s: %s", root, exc)
            return
        _failed.pop(root.resolve(), None)
        _histories = {**_histories, history.root: history}


def detach(root: Path) -> None:
    global _histories  # pylint: disable=global-statement
    with _registry_lock:
        _failed.pop(root.resolve(), None)
        history = _histories.get(root.resolve())
        if history is None:
            return
        _histories = {r: h for r, h in _histories.items() if h is not history}
    history.close()


def outside(action: str) -> Change:
    """A change that did not come through Cerebrum."""
    return Change(action, "outside")


@contextmanager
def change(
    root: Path, action: str, account: str | None, channel: str
) -> Iterator[None]:
    """Every note written in this block, in this thread, was changed by
    `account`, as one change. None for a change from outside Cerebrum."""
    if history_of(root) is None:
        yield
        return
    token = _current.set(Change(action, channel, account))
    try:
        yield
    finally:
        _current.reset(token)


def _record(
    file: Path,
    notes: Callable[[], Sequence[tuple[Path, bytes | None]]],
    before: Callable[[], Sequence[tuple[Path, bytes | None]]],
    action: str,
) -> None:
    if not _histories:
        return
    file = file.resolve()
    history = next(
        (h for h in _histories.values() if file.is_relative_to(h.root)), None
    )
    if history is None:
        return

    def named(
        files: Sequence[tuple[Path, bytes | None]],
    ) -> list[tuple[str, bytes | None]]:
        paths = [
            (f.resolve().relative_to(history.root).as_posix(), c) for f, c in files
        ]
        return [(path, c) for path, c in paths if not is_hidden_path(path)]

    try:
        history.record(
            _current.get() or outside(action), named(notes()), named(before())
        )
    except Exception:  # noqa: BLE001 -- the note is saved; the next scan finds it
        logger.warning("could not add %s to the history", file, exc_info=True)


def saved(file: Path, content: bytes, before: bytes | None) -> None:
    """`file` was written. `before` is what it held, None when it
    is new. The caller holds its lock."""
    _record(file, lambda: [(file, content)], lambda: [(file, before)], "edit")


def removed(file: Path, before: bytes | None) -> None:
    """`file` was deleted, or put in the trash."""
    _record(file, lambda: [(file, None)], lambda: [(file, before)], "delete")


def moved(old: Path, new: Path) -> None:
    """The note at `old` is at `new` now, with the same bytes. A place in the
    trash is no place in the history."""

    def notes() -> list[tuple[Path, bytes | None]]:
        return [(old, None), (new, new.read_bytes())]

    _record(new, notes, lambda: [(old, notes()[1][1])], "move")
