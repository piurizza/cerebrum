"""Copies the history that Cerebrum 0.9 and 0.10 kept in an SQLite file into the
database. The file itself is only read, so the older version still works with it."""

from __future__ import annotations

import logging
import sqlite3
import struct
import zlib
from contextlib import closing
from pathlib import Path

from cerebrum.database.pool import Connection
from cerebrum.history.errors import HistoryError
from cerebrum.history.packing import pack, unpack, unpack_change

logger = logging.getLogger(__name__)

# Its name, in the folder `<index file>-history`.
FILE_NAME = "history.sqlite3"
_FORMAT = 1
_COLUMNS = "n, path, at, account, channel, action, kind, other, hash, base, depth, data"


def copy_file(old: Path, conn: Connection, history: int, longest_path: int) -> None:
    """Copy the file `old` into the empty `history`, in the caller's transaction:
    the numbers and the cursors stay the same. Leaves out versions of notes whose
    path has more than `longest_path` bytes."""
    try:
        uri = f"{old.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as source:
            # One moment, should the older version still run.
            source.execute("BEGIN")
            version = source.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                # Made and never used.
                return
            if version != _FORMAT:
                raise HistoryError(f"{old} is from another version of Cerebrum")
            _copy(source, conn, history, longest_path)
    except sqlite3.Error as exc:
        raise HistoryError(f"{old} could not be copied: {exc}") from exc
    logger.info("Cerebrum no longer uses %s", old)


def _copy(
    source: sqlite3.Connection, conn: Connection, history: int, longest_path: int
) -> None:
    count = source.execute("SELECT count(*) FROM versions").fetchone()[0]
    logger.info("copying a history of %d versions to the database", count)
    # What builds on a version that is left out needs its whole text.
    orphans = {
        row[0]
        for row in source.execute(
            "SELECT n FROM versions WHERE base IN"
            " (SELECT n FROM versions WHERE length(path) > ?)",
            (longest_path,),
        )
    }
    rows = source.execute(
        f"SELECT {_COLUMNS} FROM versions WHERE length(path) <= ? ORDER BY n",  # noqa: S608
        (longest_path,),
    )
    copied = 0
    into = f"COPY note_versions (history, {_COLUMNS}) FROM STDIN"
    with conn.cursor() as cursor, cursor.copy(into.encode()) as copy:
        for row in rows:
            if row[0] in orphans:
                row = (*row[:-3], None, 0, _whole(source, row[0]))
            copy.write_row((history, *row))
            copied += 1
    if copied < count:
        logger.warning("left out %d versions, whose paths are too long", count - copied)
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO history_starts (history, id, secret, after)"
            " VALUES (%s, %s, %s, %s)",
            [
                (history, *row)
                for row in source.execute("SELECT id, secret, after FROM starts")
            ],
        )
    last = source.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'versions'"
    ).fetchone()
    forgotten = source.execute("SELECT max(n) FROM forgotten").fetchone()
    conn.execute(
        "UPDATE histories SET last = %s, forgotten = %s WHERE id = %s",
        (last[0] if last else 0, forgotten[0], history),
    )


def _whole(source: sqlite3.Connection, n: int) -> bytes | None:
    """The text of the version `n`, by itself. None when it is damaged."""
    steps: list[bytes] = []
    at: int | None = n
    while at is not None:
        row = source.execute(
            "SELECT base, data FROM versions WHERE n = ?", (at,)
        ).fetchone()
        if row is None or row[1] is None or (row[0] or 0) >= at:
            return None
        at = row[0]
        steps.append(row[1])
    try:
        text = unpack(steps.pop())
        while steps:
            text = unpack_change(steps.pop(), text)
    except (zlib.error, struct.error):
        return None
    return pack(text)
