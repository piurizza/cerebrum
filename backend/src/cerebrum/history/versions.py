"""A vault's history in the database. Each row is what one change did to one
note, in the order of the saves."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import struct
import threading
import time
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from cerebrum.database.pool import Connection, Pool
from cerebrum.history.copy_file import copy_file
from cerebrum.history.errors import HistoryError
from cerebrum.history.packing import pack, pack_change, unpack, unpack_change

logger = logging.getLogger(__name__)

# More steps make the history smaller and an old version slower to read.
_MOST_STEPS = 50
# How many rows are dropped before a save gets its turn.
_AT_ONCE = 200
# Large notes take longer, so also no longer than about this.
_HOLD_SECONDS = 0.05
# An index entry in PostgreSQL holds little more. Notes with longer paths are left
# out.
LONGEST_PATH = 2000
# After a write that got no answer from the database, the next ones give up at once
# for this long: they would each wait, one after the other, with a person behind
# every one. The scan finds what they saved.
_PAUSE_SECONDS = 5.0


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

    def __init__(
        self, root: Path, vault: str, pool: Pool, old_file: Path | None = None
    ) -> None:
        """The history of the vault with the key `vault`, whose folder is `root`. The
        first time, it begins with what 0.9 or 0.10 kept in `old_file`."""
        self.root = root.resolve()
        self.vault = vault
        self._pool = pool
        # Saves wait here, and not each with a connection.
        self._writing = threading.Lock()
        self._closed = False
        # Whether the last write failed.
        self.is_failing = False
        self._last = 0
        self._paused_until = 0.0
        self._id = self._prepared(old_file)

    def _prepared(self, old_file: Path | None) -> int:
        with self._pool.connection() as conn, conn.transaction():
            # Of two servers that start together, one copies the file.
            conn.execute("SET LOCAL lock_timeout = 0")
            added = conn.execute(
                "INSERT INTO histories (vault) VALUES (%s)"
                " ON CONFLICT (vault) DO NOTHING RETURNING id",
                (self.vault,),
            ).fetchone()
            if added and old_file is not None and old_file.exists():
                copy_file(old_file, conn, added["id"], LONGEST_PATH)
            row = conn.execute(
                "SELECT id, last FROM histories WHERE vault = %s FOR UPDATE",
                (self.vault,),
            ).fetchone()
            assert row is not None  # noqa: S101
            conn.execute(
                "INSERT INTO history_starts (history, id, secret, after)"
                " SELECT %s, coalesce(max(id), 0) + 1, %s, %s"
                " FROM history_starts WHERE history = %s",
                (row["id"], secrets.token_bytes(16), row["last"], row["id"]),
            )
            return int(row["id"])

    @contextmanager
    def _changing(self) -> Iterator[Connection]:
        """One transaction. No other changes to this history in the meantime."""
        with self._writing, _failures(self.vault):
            if self._closed:
                raise HistoryError("the history is closed")
            if time.monotonic() < self._paused_until:
                raise HistoryError("the database did not answer just now")
            try:
                with self._pool.connection() as conn, conn.transaction():
                    self._lock(conn)
                    yield conn
            except psycopg.OperationalError:
                self._paused_until = time.monotonic() + _PAUSE_SECONDS
                raise

    def _lock(self, conn: Connection) -> None:
        row = conn.execute(
            "SELECT last FROM histories WHERE id = %s FOR UPDATE", (self._id,)
        ).fetchone()
        if row is None:
            raise HistoryError(f"the history of {self.vault!r} was deleted")
        self._last = row["last"]

    @contextmanager
    def _reads(self) -> Iterator[Connection]:
        """The history as it is at this moment."""
        if self._closed:
            raise HistoryError("the history is closed")
        with (
            _failures(self.vault),
            self._pool.connection() as conn,
            conn.transaction(),
        ):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield conn

    def record(
        self,
        change: Change,
        notes: Sequence[tuple[str, bytes | None]],
        before: Sequence[tuple[str, bytes | None]] = (),
    ) -> None:
        """`change` left `notes` like this: their bytes, None for one that is
        gone. `before` is how they were just before it: a version nobody has seen
        yet was written by another program, and is kept too."""
        if self._closed:
            return
        try:
            with self._changing() as db:
                self._add(db, Change("edit", "outside"), before)
                self._add(db, change, notes)
        except BaseException:
            self.is_failing = True
            # Those numbers are given out again.
            change.rows.clear()
            raise
        self.is_failing = False

    def _add(
        self,
        db: Connection,
        change: Change,
        notes: Sequence[tuple[str, bytes | None]],
    ) -> None:
        news = []
        for name, text in notes:
            path = os.fsencode(name)
            if len(path) > LONGEST_PATH:
                continue
            last = self._newest(db, path)
            if (None if text is None else _hash(text)) != (last and last.hash):
                news.append((path, text, last))
        gone = [note for note in news if note[1] is None]
        added = [n for n in news if n[1] is not None and not (n[2] and n[2].hash)]
        if change.action == "move" and len(gone) == len(added) == 1 and len(news) == 2:
            change.has_moved = True
            (old, _, was), (new, text, last) = gone[0], added[0]
            self._write(db, change, (old, None), was, moved=(new, None))
            self._write(db, change, (new, text), last, moved=(old, was))
            return
        for path, text, last in news:
            self._write(db, change, (path, text), last)

    def _write(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        db: Connection,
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
        elif text is not None and self._is_replaced(db, change, path, text, last):
            # One change makes one version of a note.
            assert last is not None  # noqa: S101
            kind, other = last.kind, last.other
            base = self._row(db, last.base)
            self._drop(db, last.n)
        action = change.action
        if action == "move" and change.has_moved and kind == "M":
            action = "relink"
        elif action in ("edit", "create", "delete", "move") and other is None:
            # One scan finds new, changed and deleted notes at once, and a move
            # can be only a new title.
            action = _ACTIONS[kind]
        change.rows[path] = self._insert(
            db,
            (path, int(time.time()), change.account, change.channel)
            + (action, kind, other),
            self._packed(db, text, base),
        )

    def _is_replaced(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        db: Connection,
        change: Change,
        path: bytes,
        text: bytes,
        last: _Row | None,
    ) -> bool:
        """Whether `change` made the version `last`, which `text` comes after.
        Not when it took back what it had done: that is told too."""
        if last is None or not last.hash or change.rows.get(path) != last.n:
            return False
        older = self._newest(db, path, last.n)
        return older is None or older.hash != _hash(text)

    def _packed(
        self, db: Connection, text: bytes | None, base: _Row | None
    ) -> tuple[bytes | None, int | None, int, bytes | None]:
        """The columns from `hash` on."""
        if text is None:
            return None, None, 0, None
        if base is not None and base.depth < _MOST_STEPS:
            # Read back though the caller may know it: a new version must not
            # build on a damaged one.
            with suppress(HistoryError):
                data = pack_change(text, self._text(db, base.n))
                if len(data) < len(text) / 2:
                    return _hash(text), base.n, base.depth + 1, data
        return _hash(text), None, 0, pack(text)

    def _insert(self, db: Connection, *parts: tuple[object, ...]) -> int:
        self._last += 1
        db.execute(
            "WITH added AS (INSERT INTO note_versions (history, n, path, at, account,"
            " channel, action, kind, other, hash, base, depth, data)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s))"
            " UPDATE histories SET last = %s WHERE id = %s",
            [
                *(self._id, self._last),
                *(value for part in parts for value in part),
                *(self._last, self._id),
            ],
        )
        return self._last

    def _drop(self, db: Connection, n: int) -> None:
        db.execute(
            "DELETE FROM note_versions WHERE history = %s AND n = %s", (self._id, n)
        )

    def is_newest(self, path: str, text: bytes) -> bool:
        """Whether the last version of the note at `path` is `text`. For who asks
        about many notes: cheaper than a `record` that finds nothing new."""
        with _failures(self.vault), self._pool.connection() as conn:
            last = self._newest(conn, os.fsencode(path))
        return last is not None and last.hash == _hash(text)

    def paths(self) -> list[str]:
        """The notes there are, as far as the history knows."""
        with self._reads() as db:
            rows = db.execute(
                "SELECT DISTINCT ON (path) path, kind FROM note_versions"
                " WHERE history = %s ORDER BY path, n DESC",
                (self._id,),
            ).fetchall()
        return [os.fsdecode(row["path"]) for row in rows if row["kind"] != "D"]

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
                    "SELECT n, path, at, account, channel, action, kind, other"
                    " FROM note_versions WHERE history = %s AND path = %s AND n < %s"
                    " ORDER BY n DESC LIMIT %s",
                    (self._id, at_path, before or _NO_END, limit - len(found)),
                ).fetchall()
                old_path = None
                for row in rows:
                    version, other = _version(row), row["other"]
                    if version.moved_to and (found or before):
                        return found
                    found.append(version)
                    if version.moved_to:
                        return found
                    if other is not None:
                        old_path, before = other, self._left(db, other, version.n)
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
                "SELECT 1 FROM note_versions"
                " WHERE history = %s AND n = %s AND path = %s AND kind != 'D'",
                (self._id, min(n, _NO_END), os.fsencode(path)),
            ).fetchone()
            return None if row is None else self._text(db, n)

    def now(self) -> str:
        """A cursor for `after`: everything up to now is behind it."""
        with self._reads() as db:
            return self._cursor(db, self._state(db)["last"])

    def after(self, cursor: str, limit: int) -> tuple[list[Version], str, bool] | None:
        """What was done to every note since `cursor`, the oldest first and
        `limit` at most, with the cursor for what comes next and whether there
        is more already. None when what came after `cursor` is not all there any
        more, or `cursor` is not one of this history."""
        with self._reads() as db:
            state = self._state(db)
            n = self._place(db, cursor, state["last"])
            if n is None or n < state["forgotten"]:
                return None
            rows = db.execute(
                "SELECT n, path, at, account, channel, action, kind, other"
                " FROM note_versions WHERE history = %s AND n > %s"
                " ORDER BY n LIMIT %s",
                (self._id, n, limit + 1),
            ).fetchall()
            page = [_version(row) for row in rows[:limit]]
            if page:
                cursor = self._cursor(db, page[-1].n)
        return page, cursor, len(rows) > limit

    def deleted(self) -> list[Deleted]:
        """The notes that are gone and were not moved, the last deleted
        first."""
        with self._reads() as db:
            rows = db.execute(
                "SELECT gone.path, gone.at, gone.account, text.last"
                " FROM note_versions AS gone CROSS JOIN LATERAL ("
                "  SELECT max(n) AS last FROM note_versions"
                "  WHERE history = gone.history AND path = gone.path"
                "  AND n < gone.n AND kind != 'D') AS text"
                " WHERE gone.history = %s AND gone.kind = 'D' AND gone.other IS NULL"
                " AND text.last IS NOT NULL AND NOT EXISTS ("
                "  SELECT 1 FROM note_versions WHERE history = gone.history"
                "  AND path = gone.path AND n > gone.n)"
                " ORDER BY gone.n DESC",
                (self._id,),
            ).fetchall()
        return [
            Deleted(_shown(row["path"]), row["at"], row["account"], row["last"])
            for row in rows
        ]

    def forget_before(self, moment: int, stop: threading.Event | None = None) -> bool:
        """Drop the versions that were replaced or deleted before `moment`, and
        say whether there were any. A note that is older keeps its last one.
        `stop`, set by another thread, ends it early."""
        old = self._replaced_before(moment)
        if not old:
            return False
        with self._changing() as db:
            db.execute(
                "UPDATE histories SET forgotten = greatest(forgotten, %s)"
                " WHERE id = %s",
                (old[0], self._id),
            )
        # The newest first: what an older one is still needed for goes before it.
        # When this stops halfway, the next time does the rest.
        dropped = set(old)
        old.reverse()
        while old and not (stop is not None and stop.is_set()):
            until = time.monotonic() + _HOLD_SECONDS
            with self._changing() as db:
                for _ in range(min(_AT_ONCE, len(old))):
                    n = old.pop()
                    self._stand_alone(db, n, dropped)
                    self._drop(db, n)
                    if time.monotonic() > until:
                        break
        return True

    def _replaced_before(self, moment: int) -> list[int]:
        """Rows to drop, the newest first. Counted from the oldest on: after a
        save under a clock that was behind, everything newer still stays."""
        with self._reads() as db:
            first_new = db.execute(
                "SELECT n FROM note_versions WHERE history = %s AND at > %s"
                " ORDER BY n LIMIT 1",
                (self._id, moment),
            ).fetchone()
            end = first_new["n"] if first_new else _NO_END
            rows = db.execute(
                "SELECT n FROM note_versions AS old WHERE history = %s AND n < %s"
                " AND (kind = 'D' OR EXISTS ("
                "  SELECT 1 FROM note_versions WHERE history = old.history"
                "  AND path = old.path AND n > old.n AND n < %s)) ORDER BY n DESC",
                (self._id, end, end),
            ).fetchall()
        return [row["n"] for row in rows]

    def _stand_alone(self, db: Connection, n: int, dropped: set[int]) -> None:
        """Give each row that builds on `n`, and stays, its whole text."""
        rows = db.execute(
            "SELECT n FROM note_versions WHERE history = %s AND base = %s",
            (self._id, n),
        ).fetchall()
        for row in (found["n"] for found in rows):
            if row in dropped:
                continue
            try:
                data = pack(self._text(db, row))
            except HistoryError as exc:
                # It can't be read already. The others must go all the same.
                logger.warning("the history of %r: %s", self.vault, exc)
                data = None
            db.execute(
                "UPDATE note_versions SET base = NULL, depth = 0, data = %s"
                " WHERE history = %s AND n = %s",
                (data, self._id, row),
            )

    def close(self) -> None:
        """After the save that is being noted. The connections stay open: they are
        the server's."""
        with self._writing:
            self._closed = True

    def _state(self, db: Connection) -> dict[str, Any]:
        row = db.execute(
            "SELECT last, forgotten FROM histories WHERE id = %s", (self._id,)
        ).fetchone()
        if row is None:
            raise HistoryError(f"the history of {self.vault!r} was deleted")
        return row

    def _cursor(self, db: Connection, n: int) -> str:
        row = db.execute(
            "SELECT id, secret FROM history_starts WHERE history = %s"
            " ORDER BY id DESC LIMIT 1",
            (self._id,),
        ).fetchone()
        assert row is not None  # noqa: S101
        return f"{row['id']}-{n}-{_signature(row['secret'], n)}"

    def _place(self, db: Connection, cursor: str, last: int) -> int | None:
        """The row a cursor names, None when this history didn't give it out."""
        start, number, signature = cursor.split("-")
        n = int(number)
        rows = db.execute(
            "SELECT id, secret, after FROM history_starts"
            " WHERE history = %s AND id >= %s ORDER BY id LIMIT 2",
            (self._id, min(int(start), _NO_END)),
        ).fetchall()
        if not rows or rows[0]["id"] != int(start):
            return None
        if not hmac.compare_digest(_signature(rows[0]["secret"], n), signature):
            return None
        return n if n <= (rows[1]["after"] if len(rows) > 1 else last) else None

    def _newest(
        self, db: Connection, path: bytes, before: int | None = None
    ) -> _Row | None:
        row = db.execute(
            "SELECT n, kind, hash, base, depth, other FROM note_versions"
            " WHERE history = %s AND path = %s AND n < %s ORDER BY n DESC LIMIT 1",
            (self._id, path, before or _NO_END),
        ).fetchone()
        return None if row is None else _Row(**row)

    def _row(self, db: Connection, n: int | None) -> _Row | None:
        row = db.execute(
            "SELECT n, kind, hash, base, depth, other FROM note_versions"
            " WHERE history = %s AND n = %s",
            (self._id, n),
        ).fetchone()
        return None if row is None else _Row(**row)

    def _left(self, db: Connection, path: bytes, before: int) -> int:
        """The row where the last note moved away from `path`, when it is there."""
        row = db.execute(
            "SELECT n FROM note_versions WHERE history = %s AND path = %s AND n < %s"
            " AND kind = 'D' AND other IS NOT NULL ORDER BY n DESC LIMIT 1",
            (self._id, path, before),
        ).fetchone()
        return before if row is None else int(row["n"])

    def _text(self, db: Connection, n: int) -> bytes:
        """The text of a row that has one."""
        rows = db.execute(
            "WITH RECURSIVE steps AS ("
            " SELECT n, base, data, hash FROM note_versions"
            "  WHERE history = %(history)s AND n = %(n)s"
            " UNION ALL"
            " SELECT older.n, older.base, older.data, older.hash"
            "  FROM steps JOIN note_versions AS older ON older.history = %(history)s"
            "  AND older.n = steps.base AND older.n < steps.n"
            ") SELECT base, data, hash FROM steps ORDER BY n DESC",
            {"history": self._id, "n": n},
        ).fetchall()
        if (
            not rows
            or rows[-1]["base"] is not None
            or any(row["data"] is None for row in rows)
        ):
            raise HistoryError(f"version {n} is damaged")
        try:
            text = unpack(rows[-1]["data"])
            for row in reversed(rows[:-1]):
                text = unpack_change(row["data"], text)
        except (zlib.error, struct.error) as exc:
            raise HistoryError(f"version {n} is damaged") from exc
        if _hash(text) != rows[0]["hash"]:
            raise HistoryError(f"version {n} is damaged")
        return text


@contextmanager
def _failures(vault: str) -> Iterator[None]:
    try:
        yield
    except psycopg.Error as exc:
        raise HistoryError(f"the history of {vault!r}: {exc}") from exc


_ACTIONS = {"A": "create", "M": "edit", "D": "delete"}
# More than any version's number: the largest a `bigint` can be.
_NO_END = 2**63 - 1


def is_beginning(cursor: str) -> bool:
    """Whether it was given out before the first change."""
    return cursor.split("-")[1] == "0"


def _signature(secret: bytes, n: int) -> str:
    return hmac.digest(secret, str(n).encode(), "sha256").hex()[:16]


def _hash(text: bytes) -> bytes:
    return hashlib.sha256(text).digest()


def _version(row: dict[str, Any]) -> Version:
    is_gone = row["kind"] == "D"
    elsewhere = None if row["other"] is None else _shown(row["other"])
    return Version(
        n=row["n"],
        path=_shown(row["path"]),
        at=row["at"],
        account=row["account"],
        channel=row["channel"],
        action=row["action"],
        deleted=is_gone,
        moved_from=None if is_gone else elsewhere,
        moved_to=elsewhere if is_gone else None,
    )


def _shown(path: bytes) -> str:
    return path.decode(errors="replace")
