"""Statements straight to the accounts database, for what a test sets up or looks at."""

import sqlite3
from collections.abc import Iterable, Mapping, Sequence

from cerebrum import auth_db as accounts
from cerebrum.auth_db import AccountsStore


def raw(auth_db: AccountsStore) -> sqlite3.Connection:
    return auth_db._conn  # pylint: disable=protected-access


def run(
    auth_db: AccountsStore,
    sql: str,
    params: Sequence[object] | Mapping[str, object] = (),
) -> sqlite3.Cursor:
    with auth_db.writing() as conn:
        return conn.execute(sql, params)


def run_many(
    auth_db: AccountsStore, sql: str, params: Iterable[Sequence[object]]
) -> None:
    with auth_db.writing() as conn:
        conn.executemany(sql, params)


def in_use(auth_db: AccountsStore) -> bool:
    """Whether somebody is in a `reading()` or `writing()` block."""
    return auth_db._holder is not None  # pylint: disable=protected-access


def token_audience(auth_db: AccountsStore) -> str:
    with auth_db.reading() as conn:
        return accounts.token_audience(conn)


def dump(auth_db: AccountsStore) -> str:
    """Everything in the database."""
    with auth_db.reading() as conn:
        return "\n".join(conn.iterdump())


def in_transaction(auth_db: AccountsStore) -> bool:
    return raw(auth_db).in_transaction
