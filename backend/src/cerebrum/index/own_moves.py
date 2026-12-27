"""The moves of notes made here in the last minutes. The watcher sees them on disk too,
and would relink a note a second time: its own links would then be rewritten as if it
still were in its old folder, and break.

They are in the vault's index, as another server process may be the one that
watches."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager

from cerebrum.index.index_file import IndexFile
from cerebrum.notes.service import NoteTheMove

logger = logging.getLogger(__name__)

# Longer than the watcher takes to see a move, and to pair a file that came with one
# that went (`WATCHER_RENAME_PAIRING_WINDOW_SECONDS`).
_REMEMBERED = 600.0

type Move = tuple[str, str]

# Those that could not be written to the index, by when: at least this process then
# knows them. Without that, a move would break links when the disk is full.
_unwritten: dict[tuple[IndexFile, Move], float] = {}


def _remember(index: IndexFile, move: Move) -> None:
    """Never fails."""
    old, new = move
    now = time.time()
    for key, at in list(_unwritten.items()):
        if at < now - _REMEMBERED:
            _unwritten.pop(key, None)
    _unwritten.pop((index, (new, old)), None)
    try:
        with index.writing() as conn:
            conn.execute("DELETE FROM own_moves WHERE at < ?", (now - _REMEMBERED,))
            # Back again is another move, that a program may make.
            _delete(conn, (new, old))
            conn.execute(
                "INSERT OR REPLACE INTO own_moves (old, new, at) VALUES (?, ?, ?)",
                (old, new, now),
            )
    except sqlite3.Error:
        _unwritten[(index, move)] = now
        logger.warning("could not note a move in the index", exc_info=True)


def _forget(index: IndexFile, move: Move) -> None:
    """The move wasn't made, or has been undone."""
    _unwritten.pop((index, move), None)
    try:
        with index.writing() as conn:
            _delete(conn, move)
    except sqlite3.Error:
        logger.warning("could not take a move out of the index", exc_info=True)


def noted_in(index: IndexFile) -> NoteTheMove:
    """The `note_the_move` of `move_note`, for the vault of `index`."""

    @contextmanager
    def noted(old: str, new: str) -> Iterator[None]:
        _remember(index, (old, new))
        try:
            yield
        except BaseException:
            _forget(index, (old, new))
            raise

    return noted


def is_own(index: IndexFile, move: Move) -> bool:
    old, new = move
    if (index, (new, old)) in _unwritten:
        # Moved back here, which the index doesn't know: it may still have the first.
        _forget(index, (new, old))
        _forget(index, move)
        return False
    if _unwritten.get((index, move), 0) >= time.time() - _REMEMBERED:
        return True
    with index.reading() as conn:
        since = time.time() - _REMEMBERED
        own, back = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM own_moves WHERE (old, new) = (?1, ?2)"
            " AND at >= ?3),"
            " EXISTS (SELECT 1 FROM own_moves WHERE (old, new) = (?2, ?1))",
            (old, new, since),
        ).fetchone()
    if own:
        return True
    # Another program's. When it only took a move of ours back, a later one like
    # ours isn't ours.
    if back:
        _forget(index, (new, old))
    return False


def _delete(conn: sqlite3.Connection, move: Move) -> None:
    conn.execute("DELETE FROM own_moves WHERE old = ? AND new = ?", move)
