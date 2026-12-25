"""The saves that are not in the history's repository yet."""

from __future__ import annotations

import os
import sqlite3
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    change TEXT NOT NULL,
    at INTEGER NOT NULL,
    account TEXT,
    channel TEXT NOT NULL,
    action TEXT NOT NULL,
    path BLOB NOT NULL,
    content BLOB
);
CREATE TABLE IF NOT EXISTS journal (id TEXT NOT NULL);
"""


@dataclass(frozen=True)
class Change:
    """One thing somebody did, which can touch several notes."""

    id: str
    action: str
    # `web`, `api` or `mcp`, or `outside` for a change that did not come
    # through Cerebrum, which has no account.
    channel: str
    account: str | None = None


@dataclass(frozen=True)
class Entry:
    """What one change did to one note: its new bytes, None when it is gone."""

    id: int
    change: Change
    at: int
    path: str
    content: bytes | None


class Journal:
    """Callers hold the vault history's lock."""

    def __init__(self, file: Path) -> None:
        self._db = sqlite3.connect(file, check_same_thread=False, timeout=5)
        try:
            self._db.execute("PRAGMA journal_mode=WAL")
            # A killed server loses nothing with this; a power cut can lose
            # the last moments, as it can for the note files themselves.
            self._db.execute("PRAGMA synchronous=NORMAL")
            # Text that is committed doesn't linger in the file.
            self._db.execute("PRAGMA secure_delete=ON")
            with self._db:
                self._db.executescript(_SCHEMA)
                row = self._db.execute("SELECT id FROM journal").fetchone()
                if row is None:
                    row = (uuid.uuid4().hex,)
                    self._db.execute("INSERT INTO journal VALUES (?)", row)
        except BaseException:
            self._db.close()
            raise
        # Tells this journal's entry numbers from those of one that was lost.
        self.id: str = row[0]

    def add(
        self, change: Change, at: int, notes: Sequence[tuple[str, bytes | None]]
    ) -> list[int]:
        """Record what `change` did to `notes`, all of it or nothing."""
        with self._db:
            return [
                int(
                    self._db.execute(
                        "INSERT INTO pending"
                        " (change, at, account, channel, action, path, content)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            change.id,
                            at,
                            change.account,
                            change.channel,
                            change.action,
                            os.fsencode(path),
                            content,
                        ),
                    ).lastrowid
                    or 0
                )
                for path, content in notes
            ]

    def each(self, before: int | None = None) -> Iterator[Entry]:
        """The entries, those numbered below `before` when it is given, the
        oldest first."""
        for row in self._db.execute(
            "SELECT id, change, action, channel, account, at, path, content"
            " FROM pending WHERE ? IS NULL OR id < ? ORDER BY id",
            (before, before),
        ):
            yield Entry(row[0], Change(*row[1:5]), row[5], os.fsdecode(row[6]), row[7])

    def entries(self, before: int | None, most_bytes: int) -> list[Entry]:
        """The first of `each`, until they hold `most_bytes`."""
        entries: list[Entry] = []
        size = 0
        for entry in self.each(before):
            if entries and size >= most_bytes:
                break
            entries.append(entry)
            size += len(entry.content or b"")
        return entries

    def drop_through(self, last: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM pending WHERE id <= ?", (last,))

    def size(self) -> int:
        """Bytes waiting, and one more for each entry, so that 0 means none."""
        return int(
            self._db.execute(
                "SELECT COALESCE(SUM(1 + COALESCE(LENGTH(content), 0)), 0) FROM pending"
            ).fetchone()[0]
        )

    def tidy(self) -> None:
        """Empty the write-ahead log, which still has the dropped entries."""
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self) -> None:
        self._db.close()
