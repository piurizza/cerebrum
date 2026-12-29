"""Statements straight to the accounts database, for what a test sets up or looks at."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

import psycopg
from psycopg import sql as names

from cerebrum import auth_db as accounts
from cerebrum.accounts.service import User
from cerebrum.accounts.sessions import insert_session
from cerebrum.auth_db import AccountsStore


class Row:
    """A row whose values are there by name, by position and in a loop."""

    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        self._columns, self._values = list(columns), list(values)

    def __getitem__(self, key: str | int) -> Any:
        return self._values[key if isinstance(key, int) else self._columns.index(key)]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __eq__(self, other: object) -> bool:
        return list(self) == list(other) if isinstance(other, Row) else False

    def __repr__(self) -> str:
        return repr(dict(zip(self._columns, self._values, strict=True)))

    def keys(self) -> list[str]:
        return self._columns


def _rows(cursor: psycopg.Cursor[Any]) -> psycopg.rows.RowMaker[Row]:
    columns = [column.name for column in cursor.description or ()]
    return lambda values: Row(columns, values)


def run(
    auth_db: AccountsStore,
    sql: str,
    params: Sequence[object] | Mapping[str, object] | None = None,
) -> psycopg.Cursor[Any]:
    with auth_db.writing() as conn:
        return conn.cursor(row_factory=_rows).execute(sql.encode(), params)


def run_many(
    auth_db: AccountsStore, sql: str, params: Iterable[Sequence[object]]
) -> None:
    with auth_db.writing() as conn:
        conn.cursor().executemany(sql.encode(), params)


def in_use(auth_db: AccountsStore) -> bool:
    """Whether somebody is in a `writing()` block."""
    return auth_db._writing.locked()  # pylint: disable=protected-access


def token_audience(auth_db: AccountsStore) -> str:
    with auth_db.reading() as conn:
        return accounts.token_audience(conn)


def dump(auth_db: AccountsStore) -> str:
    """Everything in the database."""
    tables = run(
        auth_db,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'",
    ).fetchall()
    text = []
    with auth_db.reading() as conn:
        for (table,) in tables:
            every = names.SQL("SELECT * FROM {}").format(names.Identifier(table))
            text += [repr(row) for row in conn.execute(every)]
    return "\n".join(text)


def in_transaction(auth_db: AccountsStore) -> bool:
    """Whether some connection has written what isn't committed yet."""
    # pylint: disable-next=protected-access
    with auth_db._pool.connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM pg_stat_activity WHERE datname = current_database()"
            " AND backend_xid IS NOT NULL AND pid <> pg_backend_pid()"
        ).fetchone()
    return row is not None


def session_of(user: User, auth_db: AccountsStore) -> tuple[str, str]:
    """A session of `user` without signing in: its access and refresh token."""
    with auth_db.writing() as conn:
        return insert_session(conn, user.id)
