"""The moves of notes made here in the last minutes. The watcher sees them on disk too,
and would relink a note a second time: its own links would then be rewritten as if it
still were in its old folder, and break.

They are in the vault's index, as another server process may be the one that
watches. When the process that makes a move dies before the links to the note are
rewritten, a later scan does the rest (`indexer.py`)."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from cerebrum.index.index_file import IndexFile
from cerebrum.notes.service import NoteTheMove

logger = logging.getLogger(__name__)

# Longer than the watcher takes to see a move, and to pair a file that came with one
# that went (`WATCHER_RENAME_PAIRING_WINDOW_SECONDS`).
_REMEMBERED = 600.0

# After this long a scan finishes a move. Too early does little harm: only links that
# still lead to the old path are rewritten.
_UNFINISHED_SECONDS = 60.0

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
            conn.execute(
                "INSERT OR REPLACE INTO unfinished_moves (old, new, at)"
                " VALUES (?, ?, ?)",
                (old, new, now),
            )
            # Of a move to `old` that is not finished, the links now go to `new`.
            _go_on(conn, old, new)
    except sqlite3.Error:
        _unwritten[(index, move)] = now
        logger.warning("could not note a move in the index", exc_info=True)


def _forget(index: IndexFile, move: Move) -> None:
    """The move wasn't made, or has been undone."""
    _unwritten.pop((index, move), None)
    try:
        with index.writing() as conn:
            _delete(conn, move)
            _finish(conn, move)
            _go_on(conn, move[1], move[0])
    except sqlite3.Error:
        logger.warning("could not take a move out of the index", exc_info=True)


def noted_in(index: IndexFile) -> NoteTheMove:
    """The `note_the_move` of `move_note`, for the vault of `index`."""

    @contextmanager
    def noted(old: str, new: str) -> Iterator[Callable[[], None]]:
        _remember(index, (old, new))
        try:
            yield lambda: finished(index, (old, new))
        except BaseException:
            _forget(index, (old, new))
            raise

    return noted


def finished(index: IndexFile, move: Move) -> None:
    """Every link to the note leads to where it is now. Never fails."""
    try:
        with index.writing() as conn:
            _finish(conn, move)
    except sqlite3.Error:
        logger.warning("could not note the end of a move", exc_info=True)


def unfinished(index: IndexFile) -> list[Move]:
    """The moves whose process seems to have died, the oldest first."""
    with index.reading() as conn:
        rows = conn.execute(
            "SELECT old, new FROM unfinished_moves WHERE at < ? ORDER BY at",
            (time.time() - _UNFINISHED_SECONDS,),
        ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _go_on(conn: sqlite3.Connection, old: str, new: str) -> None:
    conn.execute(
        "UPDATE OR REPLACE unfinished_moves SET new = ? WHERE new = ?", (new, old)
    )
    conn.execute("DELETE FROM unfinished_moves WHERE old = new")


def _finish(conn: sqlite3.Connection, move: Move) -> None:
    conn.execute("DELETE FROM unfinished_moves WHERE old = ? AND new = ?", move)


def is_own(index: IndexFile, move: Move) -> bool:
    old, new = move
    back = (new, old)
    with index.reading() as conn:
        rows = conn.execute(
            "SELECT old, new, at FROM own_moves"
            " WHERE (old, new) IN (VALUES (?1, ?2), (?2, ?1))",
            move,
        ).fetchall()
    noted = {(row[0], row[1]): row[2] for row in rows}
    # What could not be written is only known here.
    made, undone = (
        max(noted.get(one, 0), _unwritten.get((index, one), 0)) for one in (move, back)
    )
    if made >= time.time() - _REMEMBERED and made > undone:
        return True
    # Another program's. When it only took a move of ours back, a later one like
    # ours isn't ours.
    if undone:
        _forget(index, back)
        if made:
            _forget(index, move)
    return False


def _delete(conn: sqlite3.Connection, move: Move) -> None:
    conn.execute("DELETE FROM own_moves WHERE old = ? AND new = ?", move)
