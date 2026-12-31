"""One vault's index: an SQLite file that several threads, and several server
processes on the same machine, read and write at once."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cerebrum.index.word_index import WordIndex

logger = logging.getLogger(__name__)

# How long a write waits for one of another process, in milliseconds.
BUSY_TIMEOUT_MS = 5000
# Reads that run at the same moment. SQLite reads outside Python's lock, so they
# use the processor's cores; more reads than cores only slow each other down.
MOST_READERS = max(4, os.cpu_count() or 4)


def read_rows(
    conn: sqlite3.Connection,
    sql: str,
    params: Mapping[str, object] | Sequence[object] = (),
) -> list[dict[str, Any]]:
    """The rows of the query `sql` by column name, handed over in one piece.

    sqlite3 lets go of Python's lock at every row it fetches, and then waits for its
    turn again, up to 5 ms each time while other threads are busy: with four reads at
    once, a list of thousands of notes took most of a second.

    As JSON, so not for bytes, nor for a number that must be exact to the last digit
    (older SQLite versions write 15)."""
    names = _names_of(conn, sql, params)
    columns = ", ".join(f'"{name}"' for name in names)
    # The LIMIT keeps the query whole: `bm25` and `snippet` only work inside it.
    [packed] = conn.execute(
        f"SELECT json_group_array(json_array({columns}))"
        f" FROM (SELECT * FROM ({sql}) LIMIT -1)",
        params,
    ).fetchone()
    return [dict(zip(names, row, strict=True)) for row in json.loads(packed)]


# By query. There are as many as the filters of a search can be put together.
_names: dict[str, list[str]] = {}
_MOST_NAMES = 500


def _names_of(
    conn: sqlite3.Connection,
    sql: str,
    params: Mapping[str, object] | Sequence[object],
) -> list[str]:
    names = _names.get(sql)
    if names is None:
        cursor = conn.execute(f"SELECT * FROM ({sql}) LIMIT 0", params)
        names = [column[0] for column in cursor.description]
        if len(_names) >= _MOST_NAMES:
            _names.clear()
        _names[sql] = names
    return names


# The write-ahead log grows to about 4 MB on its own and to 12 MB in a full rescan.
LONG_LOG_BYTES = 32 * 1024 * 1024
# How long to wait then for the running reads, here and in other processes, and when
# to try again if one took longer.
_LOG_WAIT_SECONDS = 0.5
_LOG_BUSY_MS = 200
_LOG_AGAIN_SECONDS = 30


# By length, words with the number of notes that have each.
type WordsByLength = dict[int, list[tuple[str, int]]]


class _Turns:
    """At most `most` threads at once, the others in the order they came: with a
    semaphore, one that has just ended often comes in again before them."""

    def __init__(self, most: int) -> None:
        self._lock = threading.Lock()
        self._free = most
        self._most = most
        self._waiting: deque[threading.Lock] = deque()
        self._held_back = False
        self._nobody = threading.Event()

    @contextmanager
    def turn(self) -> Iterator[None]:
        gate = None
        with self._lock:
            if self._free and not self._held_back:
                self._free -= 1
            else:
                gate = threading.Lock()
                gate.acquire()  # pylint: disable=consider-using-with
                self._waiting.append(gate)
        if gate is not None:
            # Until `turn` of another thread ends and hands its place over.
            gate.acquire()  # pylint: disable=consider-using-with
        try:
            yield
        finally:
            with self._lock:
                self._free += 1
                self._let_in()

    @contextmanager
    def nobody(self, seconds: float) -> Iterator[bool]:
        """Lets nobody in during the block. False when those who were in took
        longer than `seconds` to end. For one thread at a time."""
        with self._lock:
            self._held_back = True
            self._nobody.clear()
            self._let_in()
        try:
            yield self._nobody.wait(seconds)
        finally:
            with self._lock:
                self._held_back = False
                self._let_in()

    def _let_in(self) -> None:
        if self._held_back:
            if self._free == self._most:
                self._nobody.set()
            return
        while self._free and self._waiting:
            self._free -= 1
            self._waiting.popleft().release()


class IndexFile:  # pylint: disable=too-many-instance-attributes
    """The index of a vault. `reading` and `writing` are the only ways in.

    SQLite's write-ahead log lets any number of connections read while one
    writes, in this process or another; a read sees the index as it was when it
    began. It needs memory the processes share, so the file must be on a disk of
    this machine, not a network folder.

    A connection belongs to one block at a time: sqlite3 can't run statements of
    two threads on one, and SQLite keeps a transaction for each connection, not
    for each caller."""

    def __init__(
        self,
        writer: sqlite3.Connection,
        path: Path | None = None,
        prepare_reader: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        """`writer` is ready to use. Without a `path` the index is only in
        memory: `writer` is its one connection, for reads too."""
        self._writer = writer
        self._write_lock = threading.Lock()
        self._path = path
        self._file_id = _file_id(path)
        self._prepare_reader = prepare_reader
        # What ranks the notes of a large vault; see `word_index.py`.
        self.words: WordIndex | None = None
        self._turns = _Turns(MOST_READERS)
        # Guards the two below, for no longer than it takes to touch them.
        self._state_lock = threading.Lock()
        self._idle: list[sqlite3.Connection] = []
        self._keep_idle = True
        self._closed = False
        self._emptying = threading.Lock()
        self._log_again_at = 0.0
        self._seen_version = 0
        # The words of the notes, kept by `spelling.py`, and the state of the index
        # they are from.
        self.known_words: tuple[str, WordsByLength] = ("", {})

    @contextmanager
    def reading(self) -> Iterator[sqlite3.Connection]:
        """A connection to read with. Everything read in the block is from the
        same moment. Fetch every row of a query (`fetchall`, or one that has only
        one): a query still open keeps the connection at this moment for whoever
        reads with it next. Not to be used inside another block of this index."""
        with self._noticing_damage(), self._turns.turn():
            conn = self._take_reader()
            if conn is None:
                with self._write_lock, transaction(self._writer, "BEGIN"):
                    yield self._writer
                return
            try:
                with transaction(conn, "BEGIN"):
                    yield conn
            finally:
                self._give_back(conn)

    @contextmanager
    def writing(self) -> Iterator[sqlite3.Connection]:
        """The connection to write with, in a transaction: kept when the block
        ends, undone when it raises. One block at a time, over all processes, so
        what is read in it still holds when it is written. Not to be used inside
        another block of this index."""
        with (
            self._noticing_damage(),
            self._write_lock,
            transaction(self._writer, "BEGIN IMMEDIATE"),
        ):
            yield self._writer
        self._empty_long_log()

    @contextmanager
    def _noticing_damage(self) -> Iterator[None]:
        try:
            yield
        except sqlite3.DatabaseError as exc:
            if is_damage(exc):
                self._delete_damaged(exc)
            raise

    def check(self) -> None:
        """Looks for damage in all of the file, its words included. A large vault's
        takes seconds."""
        with contextlib.suppress(sqlite3.DatabaseError), self.reading() as conn:
            [found] = conn.execute("PRAGMA quick_check(1)").fetchone()
            if found != "ok":
                self._delete_damaged(found)

    def _delete_damaged(self, why: object) -> None:
        """All in it can be read from the notes again: `reopen_vaults` does so once the
        file is gone, in every process. Until then this one is used on."""
        if self._path is not None and self.is_there():
            logger.error(
                "the index %s is damaged (%s); it is built again", self._path, why
            )
            delete_index(self._path)

    def changed_elsewhere(self) -> bool:
        """Whether another process wrote since this was last asked."""
        # A write that is running here says nothing: the next look sees the rest.
        # pylint: disable-next=consider-using-with
        if not self._write_lock.acquire(blocking=False):
            return False
        try:
            version = self._writer.execute("PRAGMA data_version").fetchone()[0]
        except sqlite3.Error:
            return False
        finally:
            self._write_lock.release()
        seen, self._seen_version = self._seen_version, version
        return bool(version != seen)

    def _empty_long_log(self) -> None:
        """SQLite starts the write-ahead log over only when it finds nobody
        reading from it, which under constant searches may never happen. So new
        reads are held back until the running ones have ended."""
        if self._path is None or time.monotonic() < self._log_again_at:
            return
        try:
            if os.path.getsize(f"{self._path}-wal") < LONG_LOG_BYTES:
                return
        except OSError:
            return
        # pylint: disable-next=consider-using-with
        if not self._emptying.acquire(blocking=False):
            return
        try:
            with self._turns.nobody(_LOG_WAIT_SECONDS) as alone:
                done = alone and self._empty_log()
            if not done:
                self._log_again_at = time.monotonic() + _LOG_AGAIN_SECONDS
        finally:
            self._emptying.release()

    def _empty_log(self) -> bool:
        """False when another write, or a read of another process, was in the way:
        every new read here waits meanwhile."""
        # pylint: disable-next=consider-using-with
        if not self._write_lock.acquire(timeout=_LOG_BUSY_MS / 1000):
            return False
        try:
            self._writer.execute(f"PRAGMA busy_timeout = {_LOG_BUSY_MS}")
            try:
                [busy, *_] = self._writer.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)"
                ).fetchone()
            finally:
                self._writer.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        except sqlite3.Error:
            # What was written is kept all the same.
            return False
        finally:
            self._write_lock.release()
        return not busy

    def retire(self) -> None:
        """For an index hardly used any more: closes its idle connections, and
        from now on each one after its block."""
        with self._state_lock:
            self._keep_idle = False
            idle, self._idle = self._idle, []
        for conn in idle:
            conn.close()

    def close(self) -> None:
        """Waits for a write that is running. A read that is running ends as it
        would have; blocks opened after this raise `sqlite3.ProgrammingError`."""
        with self._state_lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for conn in idle:
            conn.close()
        with self._write_lock:
            self._writer.close()

    def is_there(self) -> bool:
        """Whether the file is still the one that was opened: not in memory, and not
        deleted since."""
        return self._path is not None and _file_id(self._path) == self._file_id

    def _take_reader(self) -> sqlite3.Connection | None:
        """None when only the writing connection has this index: one in memory,
        or a file deleted or replaced while the server runs."""
        with self._state_lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
            if self._idle:
                return self._idle.pop()
        if self._path is None or not self.is_there():
            return None
        try:
            # `rw`: never makes a file.
            conn = sqlite3.connect(
                f"{self._path.absolute().as_uri()}?mode=rw",
                uri=True,
                check_same_thread=False,
                isolation_level=None,
            )
        except sqlite3.OperationalError:
            return None
        try:
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            if self._prepare_reader is not None:
                self._prepare_reader(conn)
            conn.execute("PRAGMA query_only = ON")
        except BaseException:
            conn.close()
            raise
        return conn

    def _give_back(self, conn: sqlite3.Connection) -> None:
        with self._state_lock:
            if self._keep_idle and not self._closed:
                self._idle.append(conn)
                return
        conn.close()


def is_damage(exc: sqlite3.DatabaseError) -> bool:
    # The lowest byte is the kind of the error, the others say more.
    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    return code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def delete_index(path: Path) -> None:
    """The file last: whoever finds none makes one, with a log of its own."""
    for end in ("-wal", "-shm", ""):
        Path(f"{path}{end}").unlink(missing_ok=True)


def _file_id(path: Path | None) -> tuple[int, int] | None:
    try:
        stat = path.stat() if path is not None else None
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino) if stat is not None else None


@contextmanager
def transaction(conn: sqlite3.Connection, begin: str) -> Iterator[None]:
    """Kept when the block ends, undone when it raises."""
    conn.execute(begin)
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        # SQLite has undone it by itself after some errors, a full disk for one.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
