"""Accounts, their tokens and what they may do, the settings an admin changes in
the app, proposals and the activity log: `database/migrations/0001_accounts.sql`."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from cerebrum.database.pool import Connection, Pool, allow_long

__all__ = ["AccountsStore", "Connection", "Row", "UniqueViolation", "one"]

type Row = dict[str, Any]
UniqueViolation = psycopg.errors.UniqueViolation

# Any number that no other use of the database takes: the bytes of "accounts".
_LOCK = 0x6163636F756E7473

# To whoever asked, while it is so.
NO_DATABASE = "The database doesn't answer. Try again later."


class AccountsStore:
    """The accounts database, only reached in one of two blocks:

        with auth_db.reading() as conn:
        with auth_db.writing() as conn:

    Neither can be entered inside the other. A function that is given a
    `Connection` is one part of its caller's block, and one that is given the
    store opens its own."""

    def __init__(self, pool: Pool) -> None:
        self._pool = pool
        self._writing = threading.Lock()
        self._block = _Block()
        self._audience = ""
        self._seeing = threading.Lock()
        self.changes_seen = 0
        # What `lately_read_review_period` read, and when, by vault key.
        self.review_periods: dict[str, tuple[float, int | None]] = {}

    def forget_review_periods(self) -> None:
        self.review_periods = {}

    def audience(self) -> str:
        """`token_audience`, which never changes, read once: each request's
        credential is checked against it."""
        if not self._audience:
            with self.reading() as conn:
                self._audience = token_audience(conn)
        return self._audience

    @contextmanager
    def reading(self) -> Iterator[Connection]:
        """Each statement sees what was saved when it began. PostgreSQL refuses
        a write here."""
        with self._entered(), self._pool.connection() as conn:
            yield conn

    @contextmanager
    def writing(self, *, however_long: bool = False) -> Iterator[Connection]:
        """One transaction, undone if the block raises. No other writes in the
        meantime, so what the block has read stays true until it ends. Raises
        when another process writes for too long, unless `however_long`."""
        with self._entered(), self._writing:
            with self._pool.connection() as conn, conn.transaction():
                if however_long:
                    conn.execute("SET LOCAL lock_timeout = 0")
                    allow_long(conn)
                # Other processes; `_writing` is for this one, and held on
                # through `after_commit`.
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
                yield conn
            for then in self._block.after_commit:
                then()

    def saw(self, changes: int) -> None:
        """How often the settings and vaults had changed when a request looked
        (`following.py`)."""
        with self._seeing:
            self.changes_seen = max(self.changes_seen, changes)

    def saw_less(self, changes: int, than: int) -> None:
        """The database was put back under the running server, to `changes`, after
        `than` had been seen."""
        with self._seeing:
            if self.changes_seen == than:
                self.changes_seen = changes

    def read_changes(self) -> int:
        with self.reading() as conn:
            changes = int(one(conn.execute("SELECT changes FROM instance"))["changes"])
        self.saw(changes)
        return changes

    def after_commit(self, then: Callable[[], None]) -> None:
        """Called in a `writing()` block: do `then` once it has committed, and
        before this process's next one begins. For what the server keeps in
        memory, which must follow the database and never be ahead of it."""
        self._block.after_commit.append(then)

    @contextmanager
    def _entered(self) -> Iterator[None]:
        if self._block.entered:
            # A `writing()` would wait for itself for ever, and a `reading()`
            # would not see what the block around it has written.
            raise RuntimeError("already in a block of the accounts database")
        self._block.entered = True
        self._block.after_commit = []
        try:
            yield
        finally:
            self._block.entered = False


class _Block(threading.local):
    """The block this thread is in."""

    entered = False

    def __init__(self) -> None:
        super().__init__()
        self.after_commit: list[Callable[[], None]] = []


def one(cursor: psycopg.Cursor[Row]) -> Row:
    """The row of a statement that always gives one."""
    row = cursor.fetchone()
    assert row is not None
    return row


def hash_token(token: str) -> str:
    """The at-rest hashing convention shared by every opaque token this
    codebase stores hashed-not-plaintext -- refresh tokens, personal API
    tokens, invite tokens, and the initial setup token's lookup-adjacent
    uses. SHA-256, not Argon2: these are already high-entropy random
    values (`secrets.token_urlsafe`), so slow/memory-hard hashing would
    add latency with no security benefit (KTD4)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_audience(conn: Connection) -> str:
    """Whose access tokens this server takes: its own (see `instance`)."""
    return str(one(conn.execute("SELECT audience FROM instance"))["audience"])
