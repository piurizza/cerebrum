"""The file that holds a vault's history. Each row is what one change did to one
note, in the order of the saves."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import struct
import threading
import time
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from cerebrum.history.packing import pack, pack_change, unpack, unpack_change

logger = logging.getLogger(__name__)

FILE_NAME = "history.sqlite3"
_FORMAT = 1
# `kind` is A(dded), M(odified) or D(eleted). `other` is the note's old path where
# a move added it, and its new one where a move removed it. `data` is the text: by
# itself, or as its difference from the text of the row `base`, which is always
# an older one, `depth` steps from one that is by itself.
#
# Each start of the server adds one to `starts`, `after` the rows there were. Its
# secret signs the cursors given out until the next one: so a cursor can't be made
# up, and one from before an older backup was put back is known as such.
_SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE versions (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    path BLOB NOT NULL,
    at INTEGER NOT NULL,
    account TEXT,
    channel TEXT NOT NULL,
    action TEXT NOT NULL,
    kind TEXT NOT NULL,
    other BLOB,
    hash BLOB,
    base INTEGER,
    depth INTEGER NOT NULL,
    data BLOB
);
CREATE INDEX versions_by_path ON versions (path, n, kind);
CREATE INDEX versions_by_base ON versions (base) WHERE base IS NOT NULL;
CREATE INDEX versions_gone ON versions (n, path)
    WHERE kind = 'D' AND other IS NULL;
CREATE TABLE starts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    secret BLOB NOT NULL,
    after INTEGER NOT NULL
);
-- The newest row that was dropped for its age.
CREATE TABLE forgotten (n INTEGER NOT NULL);
INSERT INTO forgotten VALUES (0);
PRAGMA user_version = {_FORMAT};
COMMIT;
"""
# More steps make the file smaller and an old version slower to read.
_MOST_STEPS = 50
# How many rows, or free pages, are cleared before a save gets its turn.
_AT_ONCE = 200
# Large notes take longer, so also no longer than about this.
_HOLD_SECONDS = 0.05


class HistoryError(Exception):
    """The history can't be read or written."""


@dataclass
class Change:
    """One thing somebody did, which can touch several notes."""

    action: str
    # `web`, `api` or `mcp`, or `outside` for a change that did not come
    # through Cerebrum, which has no account.
    channel: str
    account: str | None = None
    # Whether it moved a note: the others it touches only get new links.
    has_moved: bool = False
    # The row it made for each note.
    rows: dict[bytes, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Version:  # pylint: disable=too-many-instance-attributes
    """What one change did to a note. `path` is where the note was after it."""

    n: int
    path: str
    at: int
    account: str | None
    channel: str
    action: str
    deleted: bool
    moved_from: str | None = None
    moved_to: str | None = None


@dataclass(frozen=True)
class Deleted:
    """A note that is gone, and the last version that had a text."""

    path: str
    at: int
    account: str | None
    last: int


@dataclass(frozen=True)
class _Row:
    n: int
    kind: str
    hash: bytes | None
    base: int | None
    depth: int
    other: bytes | None


class VaultHistory:  # pylint: disable=too-many-instance-attributes
    """The history of one vault, used from any thread."""

    def __init__(self, root: Path, folder: Path) -> None:
        self.root = root.resolve()
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._file = folder / FILE_NAME
        # Two connections, so that a save doesn't wait for a reader. Who needs
        # both locks takes the reader's first.
        self._writing = threading.Lock()
        self._reading = threading.Lock()
        self._closed = False
        # Whether the last write failed.
        self.is_failing = False
        self._writer = self._opened()
        try:
            self._prepare()
            self._reader = self._opened()
        except BaseException:
            self._writer.close()
            raise

    def _opened(self) -> sqlite3.Connection:
        return sqlite3.connect(
            self._file, check_same_thread=False, timeout=5, isolation_level=None
        )

    def _prepare(self) -> None:
        db = self._writer
        # Gives the space of dropped versions back. Only before the first table.
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        db.execute("PRAGMA journal_mode=WAL")
        # A killed server loses nothing with this; a power cut can lose the last
        # moments, which the next scan of the vault finds.
        db.execute("PRAGMA synchronous=NORMAL")
        # Dropped text doesn't linger in the file.
        db.execute("PRAGMA secure_delete=ON")
        found = db.execute("PRAGMA user_version").fetchone()[0]
        if found == 0:
            db.executescript(_SCHEMA)
        elif found != _FORMAT:
            raise HistoryError(f"{self._file} is from another version of Cerebrum")
        with self._transaction():
            db.execute(
                "INSERT INTO starts (secret, after) VALUES (?, ?)",
                (secrets.token_bytes(16), _last_row(db)),
            )

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._writer.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._writer.execute("COMMIT")
        except BaseException:
            if self._writer.in_transaction:
                self._writer.execute("ROLLBACK")
            raise

    @contextmanager
    def _reads(self) -> Iterator[sqlite3.Connection]:
        """The history as it is at this moment."""
        with self._reading:
            if self._closed:
                raise HistoryError("the history is closed")
            try:
                self._reader.execute("BEGIN")
                try:
                    yield self._reader
                finally:
                    self._reader.execute("ROLLBACK")
            except sqlite3.Error as exc:
                raise HistoryError(f"{self._file}: {exc}") from exc

    def record(
        self,
        change: Change,
        notes: Sequence[tuple[str, bytes | None]],
        before: Sequence[tuple[str, bytes | None]] = (),
    ) -> None:
        """`change` left `notes` like this: their bytes, None for one that is
        gone. `before` is how they were just before it: a version nobody has seen
        yet was written by another program, and is kept too."""
        with self._writing:
            if self._closed:
                return
            try:
                with self._transaction():
                    self._add(Change("edit", "outside"), before)
                    self._add(change, notes)
            except BaseException:
                self.is_failing = True
                # Those numbers are given out again.
                change.rows.clear()
                raise
            self.is_failing = False

    def _add(self, change: Change, notes: Sequence[tuple[str, bytes | None]]) -> None:
        news = []
        for name, text in notes:
            path = os.fsencode(name)
            last = _last(self._writer, path)
            if (None if text is None else _hash(text)) != (last and last.hash):
                news.append((path, text, last))
        gone = [note for note in news if note[1] is None]
        added = [n for n in news if n[1] is not None and not (n[2] and n[2].hash)]
        if change.action == "move" and len(gone) == len(added) == 1 and len(news) == 2:
            change.has_moved = True
            (old, _, was), (new, text, last) = gone[0], added[0]
            self._write(change, (old, None), was, moved=(new, None))
            self._write(change, (new, text), last, moved=(old, was))
            return
        for path, text, last in news:
            self._write(change, (path, text), last)

    def _write(
        self,
        change: Change,
        note: tuple[bytes, bytes | None],
        last: _Row | None,
        moved: tuple[bytes, _Row | None] | None = None,
    ) -> None:
        """Add one row. `last` is the newest of this path. `moved` is the note's
        other path, and for the new one also the newest row of the old."""
        path, text = note
        base = last if last is not None and last.hash else None
        kind = "D" if text is None else "M" if base else "A"
        other = None
        if moved is not None:
            other, base = moved
        elif text is not None and self._is_replaced(change, path, text, last):
            # One change makes one version of a note.
            assert last is not None  # noqa: S101
            kind, other = last.kind, last.other
            base = _row(self._writer, last.base)
            self._writer.execute("DELETE FROM versions WHERE n = ?", (last.n,))
        action = change.action
        if action == "move" and change.has_moved and kind == "M":
            action = "relink"
        elif action in ("edit", "create", "delete", "move") and other is None:
            # One scan finds new, changed and deleted notes at once, and a move
            # can be only a new title.
            action = _ACTIONS[kind]
        change.rows[path] = self._insert(
            (path, int(time.time()), change.account, change.channel)
            + (action, kind, other),
            self._packed(text, base),
        )

    def _is_replaced(
        self, change: Change, path: bytes, text: bytes, last: _Row | None
    ) -> bool:
        """Whether `change` made the version `last`, which `text` comes after.
        Not when it took back what it had done: that is told too."""
        if last is None or not last.hash or change.rows.get(path) != last.n:
            return False
        older = _last(self._writer, path, last.n)
        return older is None or older.hash != _hash(text)

    def _packed(
        self, text: bytes | None, base: _Row | None
    ) -> tuple[bytes | None, int | None, int, bytes | None]:
        """The columns from `hash` on."""
        if text is None:
            return None, None, 0, None
        if base is not None and base.depth < _MOST_STEPS:
            # Read back though the caller may know it: a new version must not
            # build on a damaged one.
            with suppress(HistoryError):
                data = pack_change(text, _text(self._writer, base.n))
                if len(data) < len(text) / 2:
                    return _hash(text), base.n, base.depth + 1, data
        return _hash(text), None, 0, pack(text)

    def _insert(self, *parts: tuple[object, ...]) -> int:
        added = self._writer.execute(
            "INSERT INTO versions (path, at, account, channel, action, kind, other,"
            " hash, base, depth, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [value for part in parts for value in part],
        )
        return int(added.lastrowid or 0)

    def paths(self) -> list[str]:
        """The notes there are, as far as the history knows."""
        with self._reads() as db:
            rows = db.execute(
                "SELECT path, MAX(n), kind FROM versions GROUP BY path"
            ).fetchall()
        return [os.fsdecode(path) for path, _, kind in rows if kind != "D"]

    def versions(self, path: str, before: int | None, limit: int) -> list[Version]:
        """The versions of the note at `path`, the newest first, `limit` at
        most, and only those numbered below `before` when it is given. It
        follows the note to the paths it had, and not past the moment another
        note moved away from there."""
        found: list[Version] = []
        at_path = os.fsencode(path)
        with self._reads() as db:
            while len(found) < limit:
                rows = db.execute(
                    f"SELECT {_LISTED} FROM versions"  # noqa: S608
                    " WHERE path = ? AND (? IS NULL OR n < ?) ORDER BY n DESC LIMIT ?",
                    (at_path, before, before, limit - len(found)),
                ).fetchall()
                old_path = None
                for row in rows:
                    version, other = _version(row), row[7]
                    if version.moved_to and (found or before):
                        return found
                    found.append(version)
                    if version.moved_to:
                        return found
                    if other is not None:
                        old_path, before = other, _left(db, other, version.n)
                        break
                if old_path is None:
                    return found
                at_path = old_path
        return found

    def text(self, n: int, path: str) -> bytes | None:
        """The note at `path` as the row `n` left it, None when there is none,
        or not any more."""
        with self._reads() as db:
            row = db.execute(
                "SELECT 1 FROM versions WHERE n = ? AND path = ? AND kind != 'D'",
                (n, os.fsencode(path)),
            ).fetchone()
            return None if row is None else _text(db, n)

    def now(self) -> str:
        """A cursor for `after`: everything up to now is behind it."""
        with self._reads() as db:
            return _cursor(db, _last_row(db))

    def after(self, cursor: str, limit: int) -> tuple[list[Version], str, bool] | None:
        """What was done to every note since `cursor`, the oldest first and
        `limit` at most, with the cursor for what comes next and whether there
        is more already. None when what came after `cursor` is not all there any
        more, or `cursor` is not one of this history."""
        with self._reads() as db:
            n = _place(db, cursor)
            if n is None or n < db.execute("SELECT n FROM forgotten").fetchone()[0]:
                return None
            rows = db.execute(
                f"SELECT {_LISTED} FROM versions WHERE n > ?"  # noqa: S608
                " ORDER BY n LIMIT ?",
                (n, limit + 1),
            ).fetchall()
            page = [_version(row) for row in rows[:limit]]
            if page:
                cursor = _cursor(db, page[-1].n)
        return page, cursor, len(rows) > limit

    def deleted(self) -> list[Deleted]:
        """The notes that are gone and were not moved, the last deleted
        first."""
        with self._reads() as db:
            rows = db.execute(
                "SELECT gone.path, gone.at, gone.account, ("
                "  SELECT MAX(n) FROM versions"
                "  WHERE path = gone.path AND n < gone.n AND kind != 'D') AS last"
                " FROM versions AS gone"
                " WHERE gone.kind = 'D' AND gone.other IS NULL AND last IS NOT NULL"
                " AND NOT EXISTS ("
                "  SELECT 1 FROM versions WHERE path = gone.path AND n > gone.n)"
                " ORDER BY gone.n DESC"
            ).fetchall()
        return [Deleted(_shown(row[0]), *row[1:]) for row in rows]

    def forget_before(self, moment: int) -> bool:
        """Drop the versions that were replaced or deleted before `moment`, and
        say whether there were any. A note that is older keeps its last one."""
        old = self._replaced_before(moment)
        if not old:
            return False
        with self._changing() as db:
            db.execute("UPDATE forgotten SET n = MAX(n, ?)", (old[0],))
        # The newest first: what an older one is still needed for goes before it.
        # When this stops halfway, the next time does the rest.
        dropped = set(old)
        old.reverse()
        while old:
            until = time.monotonic() + _HOLD_SECONDS
            with self._changing() as db:
                for _ in range(min(_AT_ONCE, len(old))):
                    n = old.pop()
                    self._stand_alone(db, n, dropped)
                    db.execute("DELETE FROM versions WHERE n = ?", (n,))
                    if time.monotonic() > until:
                        break
        self.tidy()
        return True

    def _replaced_before(self, moment: int) -> list[int]:
        """Rows to drop, the newest first. Counted from the oldest on: after a
        save under a clock that was behind, everything newer still stays."""
        with self._reads() as db:
            first_new = db.execute(
                "SELECT n FROM versions WHERE at > ? ORDER BY n LIMIT 1", (moment,)
            ).fetchone()
            end = first_new[0] if first_new else _last_row(db) + 1
            rows = db.execute(
                "SELECT n FROM versions AS old WHERE n < ? AND (kind = 'D' OR EXISTS ("
                "  SELECT 1 FROM versions WHERE path = old.path AND n > old.n"
                "  AND n < ?)) ORDER BY n DESC",
                (end, end),
            ).fetchall()
        return [row[0] for row in rows]

    def _stand_alone(self, db: sqlite3.Connection, n: int, dropped: set[int]) -> None:
        """Give each row that builds on `n`, and stays, its whole text."""
        for (row,) in db.execute(
            "SELECT n FROM versions WHERE base = ?", (n,)
        ).fetchall():
            if row in dropped:
                continue
            try:
                data = pack(_text(db, row))
            except HistoryError as exc:
                # It can't be read already. The others must go all the same.
                logger.warning("%s: %s", self._file, exc)
                data = None
            db.execute(
                "UPDATE versions SET base = NULL, depth = 0, data = ? WHERE n = ?",
                (data, row),
            )

    @contextmanager
    def _changing(self) -> Iterator[sqlite3.Connection]:
        with self._writing:
            if self._closed:
                raise HistoryError("the history is closed")
            with self._transaction():
                yield self._writer

    def tidy(self) -> None:
        """Give the space of what was dropped back, and empty the write-ahead
        log, which still has it."""
        free, more = -1, True
        while more:
            with self._reading, self._writing:
                if self._closed:
                    return
                db = self._writer
                db.execute(f"PRAGMA incremental_vacuum({_AT_ONCE})").fetchall()
                left = db.execute("PRAGMA freelist_count").fetchone()[0]
                more, free = 0 < left != free, left
        with self._reading, self._writing:
            if self._closed:
                return
            # Another program can be reading the file: the next time, then.
            db.execute("PRAGMA busy_timeout=0")
            try:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                db.execute("PRAGMA busy_timeout=5000")

    def close(self) -> None:
        with self._reading, self._writing:
            if not self._closed:
                self._closed = True
                self._reader.close()
                self._writer.close()


_ACTIONS = {"A": "create", "M": "edit", "D": "delete"}
_LISTED = "n, path, at, account, channel, action, kind, other"


def is_beginning(cursor: str) -> bool:
    """Whether it was given out before the first change."""
    return cursor.split("-")[1] == "0"


def _cursor(db: sqlite3.Connection, n: int) -> str:
    start, secret = db.execute(
        "SELECT id, secret FROM starts ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return f"{start}-{n}-{_signature(secret, n)}"


def _place(db: sqlite3.Connection, cursor: str) -> int | None:
    """The row a cursor names, None when this history didn't give it out."""
    start, number, signature = cursor.split("-")
    n = int(number)
    known = db.execute(
        "SELECT secret FROM starts WHERE id = ?", (int(start),)
    ).fetchone()
    if known is None or not hmac.compare_digest(_signature(known[0], n), signature):
        return None
    ended = db.execute(
        "SELECT after FROM starts WHERE id > ? ORDER BY id LIMIT 1", (int(start),)
    ).fetchone()
    return n if n <= (ended[0] if ended else _last_row(db)) else None


def _signature(secret: bytes, n: int) -> str:
    return hmac.digest(secret, str(n).encode(), "sha256").hex()[:16]


def _last_row(db: sqlite3.Connection) -> int:
    """The number of the last row there ever was."""
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'versions'")
    found = row.fetchone()
    return int(found[0]) if found else 0


def _last(
    db: sqlite3.Connection, path: bytes, before: int | None = None
) -> _Row | None:
    found = db.execute(
        "SELECT MAX(n) FROM versions WHERE path = ? AND (? IS NULL OR n < ?)",
        (path, before, before),
    ).fetchone()
    return _row(db, found[0])


def _left(db: sqlite3.Connection, path: bytes, before: int) -> int:
    """The row where the last note moved away from `path`, when it is there."""
    row = db.execute(
        "SELECT MAX(n) FROM versions WHERE path = ? AND n < ? AND kind = 'D'"
        " AND other IS NOT NULL",
        (path, before),
    ).fetchone()
    return int(row[0] or before)


def _row(db: sqlite3.Connection, n: int | None) -> _Row | None:
    row = db.execute(
        "SELECT n, kind, hash, base, depth, other FROM versions WHERE n = ?",
        (n,),
    ).fetchone()
    return None if row is None else _Row(*row)


def _text(db: sqlite3.Connection, n: int) -> bytes:
    """The text of a row that has one."""
    steps: list[bytes] = []
    digest = None
    at: int | None = n
    while at is not None:
        row = db.execute(
            "SELECT base, data, hash FROM versions WHERE n = ?", (at,)
        ).fetchone()
        if row is None or row[1] is None or (row[0] or 0) >= at:
            raise HistoryError(f"version {n} is damaged")
        digest = digest or row[2]
        at = row[0]
        steps.append(row[1])
    try:
        text = unpack(steps.pop())
        while steps:
            text = unpack_change(steps.pop(), text)
    except (zlib.error, struct.error) as exc:
        raise HistoryError(f"version {n} is damaged") from exc
    if _hash(text) != digest:
        raise HistoryError(f"version {n} is damaged")
    return text


def _hash(text: bytes) -> bytes:
    return hashlib.sha256(text).digest()


def _version(row: Sequence[object]) -> Version:
    n, path, at, account, channel, action, kind, other = row
    elsewhere = other if other is None else _shown(other)  # type: ignore[arg-type]
    return Version(
        n=n,  # type: ignore[arg-type]
        path=_shown(path),  # type: ignore[arg-type]
        at=at,  # type: ignore[arg-type]
        account=account,  # type: ignore[arg-type]
        channel=channel,  # type: ignore[arg-type]
        action=action,  # type: ignore[arg-type]
        deleted=kind == "D",
        moved_from=None if kind == "D" else elsewhere,
        moved_to=elsewhere if kind == "D" else None,
    )


def _shown(path: bytes) -> str:
    return path.decode(errors="replace")
