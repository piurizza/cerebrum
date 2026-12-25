"""Which commits touched which note, read back from the history's repository.
git can answer that too, but only by comparing every commit's folders: seconds
in a big vault. This is a copy: without it, it is made again."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from cerebrum.history.repository import HistoryError, Logged, Repository

# A file with another number is made again.
_FORMAT = 1
# The cursor of a history without a commit.
BEGINNING = "0" * 40
_SCHEMA = """
CREATE TABLE commits (
    seq INTEGER PRIMARY KEY,
    id TEXT NOT NULL,
    at INTEGER NOT NULL,
    account TEXT,
    channel TEXT NOT NULL,
    action TEXT NOT NULL
);
CREATE INDEX commits_by_id ON commits (id);
-- `kind` is git's: A(dded), M(odified) or D(eleted). `other` is the note's old
-- path where a move added it, and its new one where a move removed it.
CREATE TABLE touched (
    path BLOB NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    other BLOB,
    PRIMARY KEY (path, seq)
) WITHOUT ROWID;
CREATE INDEX touched_by_seq ON touched (seq);
CREATE TABLE first_kept (id TEXT NOT NULL);
"""


@dataclass(frozen=True)
class Version:  # pylint: disable=too-many-instance-attributes
    """What one commit did to a note. `path` is where the note was after it."""

    id: str
    seq: int
    path: str
    at: int
    account: str | None
    channel: str
    action: str
    deleted: bool
    moved_from: str | None = None
    moved_to: str | None = None


class DamagedError(HistoryError):
    """The file could not be read. An empty one is in its place."""


@dataclass(frozen=True)
class Deleted:
    """A note that is gone, and the last version that had a text."""

    path: str
    at: int
    account: str | None
    last_id: str


class Versions:
    """One thread brings it up to date; any may read."""

    def __init__(self, file: Path) -> None:
        self._file = file
        self._lock = threading.Lock()
        self._closed = False
        try:
            self._db = self._opened()
        except sqlite3.DatabaseError:
            self._db = self._opened_empty()

    def _opened_empty(self) -> sqlite3.Connection:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self._file}{suffix}").unlink(missing_ok=True)
        return self._opened()

    def _opened(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._file, check_same_thread=False, timeout=5)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            if db.execute("PRAGMA user_version").fetchone()[0] != _FORMAT:
                with db:
                    for name in ("commits", "touched", "first_kept"):
                        db.execute(f"DROP TABLE IF EXISTS {name}")
                    db.executescript(_SCHEMA)
                    db.execute(f"PRAGMA user_version = {_FORMAT}")
        except BaseException:
            db.close()
            raise
        return db

    @contextmanager
    def _using(self) -> Iterator[None]:
        with self._lock:
            if self._closed:
                raise HistoryError("the history is closed")
            try:
                yield
            except sqlite3.OperationalError as exc:
                raise HistoryError(f"{self._file.name}: {exc}") from exc
            except sqlite3.DatabaseError as exc:
                self._db.close()
                self._db = self._opened_empty()
                raise DamagedError(f"{self._file.name}: {exc}") from exc

    def follow(self, repository: Repository) -> None:
        """Take over what the repository has gained and dropped."""
        try:
            self._follow(repository)
        except DamagedError:
            self._follow(repository)

    def _follow(self, repository: Repository) -> None:
        if repository.is_empty():
            return
        first_kept = repository.first_kept()
        with self._using():
            last = self._one("SELECT id FROM commits ORDER BY seq DESC LIMIT 1")
            had = self._one("SELECT id FROM first_kept")
            knows_first = first_kept is None or self._one(
                "SELECT id FROM commits WHERE id = ?", first_kept
            )
        afresh = not (last and knows_first and repository.has(last))
        # Without the lock: this can be long.
        logged = repository.log(None if afresh else last)
        with self._using(), self._db:
            if afresh:
                for name in ("commits", "touched", "first_kept"):
                    self._db.execute(f"DELETE FROM {name}")  # noqa: S608
            for commit in logged:
                self._add(commit, is_first=afresh and commit.id == first_kept)
            if first_kept is not None and (afresh or first_kept != had):
                self._drop_before(first_kept)

    def _add(self, commit: Logged, *, is_first: bool) -> None:
        # The oldest commit left lists every note there was, whoever wrote it.
        about: tuple[str | None, ...] = (commit.account, commit.channel, commit.action)
        others: dict[str, str] = {}
        if is_first:
            about = (None, "outside", "start")
        elif commit.action == "move":
            added = [path for kind, path in commit.notes if kind == "A"]
            gone = [path for kind, path in commit.notes if kind == "D"]
            if len(added) == len(gone) == 1:
                others = {added[0]: gone[0], gone[0]: added[0]}
            else:
                # Only a new title.
                about = (commit.account, commit.channel, "edit")
        seq = self._db.execute(
            "INSERT INTO commits (id, at, account, channel, action)"
            " VALUES (?, ?, ?, ?, ?)",
            (commit.id, commit.at, *about),
        ).lastrowid
        self._db.executemany(
            "INSERT INTO touched (path, seq, kind, other) VALUES (?, ?, ?, ?)",
            [
                (
                    os.fsencode(path),
                    seq,
                    kind,
                    os.fsencode(others[path]) if path in others else None,
                )
                for kind, path in commit.notes
            ],
        )

    def _drop_before(self, first_kept: str) -> None:
        """The repository begins with `first_kept` now. A note that is older
        keeps the entry of its last change: who made it, and when."""
        seq = self._one("SELECT seq FROM commits WHERE id = ?", first_kept)
        self._db.execute(
            "DELETE FROM touched WHERE seq < (SELECT MAX(seq) FROM touched AS later"
            " WHERE later.path = touched.path AND later.seq <= ?)",
            (seq,),
        )
        self._db.execute("DELETE FROM touched WHERE seq <= ? AND kind = 'D'", (seq,))
        self._db.execute(
            "DELETE FROM commits WHERE seq < ?"
            " AND seq NOT IN (SELECT seq FROM touched)",
            (seq,),
        )
        # Its text is read from the first commit, the only one left with it.
        self._db.execute("UPDATE commits SET id = ? WHERE seq < ?", (first_kept, seq))
        self._db.execute("DELETE FROM first_kept")
        self._db.execute("INSERT INTO first_kept VALUES (?)", (first_kept,))

    def of_note(self, path: str, before: int | None, limit: int) -> list[Version]:
        """The versions of the note at `path`, the newest first, `limit` at
        most, and only those numbered below `before` when it is given. It
        follows the note to the paths it had, and not past the moment another
        note moved away from there."""
        found: list[Version] = []
        at_path = os.fsencode(path)
        with self._using():
            while len(found) < limit:
                rows = self._db.execute(
                    "SELECT c.id, c.seq, c.at, c.account, c.channel, c.action,"
                    " t.kind, t.other FROM touched AS t JOIN commits AS c USING (seq)"
                    " WHERE t.path = ? AND (? IS NULL OR seq < ?)"
                    " ORDER BY seq DESC LIMIT ?",
                    (at_path, before, before, limit - len(found)),
                ).fetchall()
                old_path = None
                for row in rows:
                    kind, other = row[6:]
                    if kind == "D" and other is not None and (found or before):
                        return found
                    found.append(_version(at_path, row))
                    if other is not None:
                        if kind == "D":
                            return found
                        old_path, before = other, row[1]
                        break
                if old_path is None:
                    return found
                at_path = old_path
        return found

    def now(self) -> str:
        """A cursor for `after`: everything up to now is behind it."""
        with self._using():
            last = self._one("SELECT id FROM commits ORDER BY seq DESC LIMIT 1")
        return last or BEGINNING

    def after(self, cursor: str, limit: int) -> tuple[list[Version], str, bool] | None:
        """What was done to every note since `cursor`, the oldest first and
        `limit` at most, with the cursor for what comes next and whether there
        is more already. None when what came after `cursor` is not all there any
        more. A cursor names a commit, with the last note given of it when it
        has more: an index made again still knows it."""
        commit, _, path = cursor.partition(":")
        with self._using():
            first_kept = self._one("SELECT id FROM first_kept")
            if commit == BEGINNING:
                seq = None if first_kept else 0
            elif path and commit == first_kept:
                # What it deleted is not in it any more.
                seq = None
            else:
                seq = self._db.execute(
                    "SELECT MAX(seq) FROM commits WHERE id = ?", (commit,)
                ).fetchone()[0]
            if seq is None:
                return None
            rows = self._db.execute(
                "SELECT c.id, c.seq, c.at, c.account, c.channel, c.action,"
                " t.kind, t.other, t.path"
                " FROM touched AS t JOIN commits AS c USING (seq)"
                " WHERE seq > ?1 OR (seq = ?1 AND ?2 != x'' AND t.path > ?2)"
                " ORDER BY seq, t.path LIMIT ?3",
                (seq, bytes.fromhex(path), limit + 1),
            ).fetchall()
        page = rows[:limit]
        if page:
            last = page[-1]
            cursor = str(last[0])
            if len(rows) > limit and rows[limit][1] == last[1]:
                cursor += f":{last[8].hex()}"
        return [_version(row[8], row[:8]) for row in page], cursor, len(rows) > limit

    def deleted(self) -> list[Deleted]:
        """The notes that are gone and were not moved, the last deleted
        first."""
        with self._using():
            rows = self._db.execute(
                "SELECT gone.path, c.at, c.account, last.id"
                " FROM touched AS gone JOIN commits AS c ON c.seq = gone.seq"
                " JOIN commits AS last ON last.seq = ("
                "  SELECT MAX(seq) FROM touched"
                "  WHERE path = gone.path AND seq < gone.seq AND kind != 'D')"
                " WHERE gone.kind = 'D' AND gone.other IS NULL AND NOT EXISTS ("
                "  SELECT 1 FROM touched WHERE path = gone.path AND seq > gone.seq)"
                " ORDER BY gone.seq DESC"
            ).fetchall()
        return [Deleted(_shown(row[0]), *row[1:]) for row in rows]

    def _one(self, query: str, *values: str) -> str | None:
        row = self._db.execute(query, values).fetchone()
        return None if row is None else row[0]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._db.close()


def _version(path: bytes, row: Sequence[str | int | bytes | None]) -> Version:
    commit, seq, at, account, channel, action, kind, other = row
    if action in ("edit", "create", "delete"):
        # One scan finds new, changed and deleted notes at once.
        action = {"A": "create", "M": "edit", "D": "delete"}[str(kind)]
    elif action == "move" and other is None:
        # The note stayed, and its links follow the one that moved.
        action = "relink"
    old_or_new = None if other is None else _shown(bytes(other))  # type: ignore[arg-type]
    return Version(
        id=str(commit),
        seq=int(seq),  # type: ignore[arg-type]
        path=_shown(path),
        at=int(at),  # type: ignore[arg-type]
        account=None if account is None else str(account),
        channel=str(channel),
        action=str(action),
        deleted=kind == "D",
        moved_from=old_or_new if kind == "A" else None,
        moved_to=old_or_new if kind == "D" else None,
    )


def _shown(path: bytes) -> str:
    return path.decode(errors="replace")
