"""Copies the accounts of Cerebrum 0.9 and 0.10, an SQLite file, into the
database: once, at the first start of 1.0.

All or nothing: every table is counted again before anything is kept. The file
itself is only read, so the older version still starts with it."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from cerebrum.auth_db import AccountsStore, one
from cerebrum.database.pool import Connection

logger = logging.getLogger(__name__)

# `PRAGMA user_version` of the file in 0.9 and 0.10.
_VERSION = 5

# Every table, each after those it refers to.
_TABLES = (
    "users",
    "refresh_tokens",
    "api_tokens",
    "invites",
    "password_resets",
    "erased_accounts",
    "oidc_identities",
    "vaults",
    "vault_rules",
    "group_rules",
    "group_members",
    "emergency_access",
    "vault_policy",
    "read_logs",
    "instance_settings",
    "vault_preferences",
    "startup_backfills",
    "instance",
    "proposals",
    "activity",
)

# What this version added to them.
_NEW = {("vaults", "times_restored"), ("instance", "changes")}


class CopyError(RuntimeError):
    """The accounts can't be copied. The message is for whoever runs the server."""


def copy_accounts(old: Path, auth_db: AccountsStore) -> bool:
    """Copy the accounts in the file `old`, unless the database has some or the
    file has none. Whether it did. Raises `CopyError`, and then the database is
    as it was."""
    try:
        with closing(_open(old)) as source, auth_db.writing(however_long=True) as conn:
            # Asked in here: of two servers that start together, one copies.
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return False
            if not source.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return False
            _refuse_other_versions(source)
            # What a new database starts with, and a server that ran without the
            # accounts has added.
            for table in reversed(_TABLES):
                conn.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
            logger.info("copying the accounts in %s to the database", old)
            rows = sum(_copy_table(source, conn, table) for table in _TABLES)
    except (sqlite3.Error, psycopg.Error, ValueError, CopyError) as exc:
        raise CopyError(
            f"The accounts of Cerebrum 0.10 in {old} could not be copied:"
            f" {_what(exc)}\nNothing was changed. The version you had still works"
            " with them."
        ) from None
    logger.info("copied %d rows. Cerebrum no longer uses %s", rows, old)
    return True


def _what(exc: Exception) -> str:
    """What went wrong, without the row, which PostgreSQL's whole message has: it
    can hold a password hash."""
    if not isinstance(exc, psycopg.Error) or not exc.diag.message_primary:
        return str(exc)
    if isinstance(exc, psycopg.errors.ForeignKeyViolation):
        # Only the number that is missing.
        return f"{exc.diag.message_primary}: {exc.diag.message_detail}"
    where = " ".join(filter(None, (exc.diag.table_name, exc.diag.constraint_name)))
    return exc.diag.message_primary + (f" ({where})" if where else "")


def is_copy_of(old: Path, auth_db: AccountsStore) -> bool:
    """Whether the accounts in the database came from the file `old`."""
    with closing(_open(old)) as source:
        row = source.execute("SELECT audience FROM instance").fetchone()
    return row is not None and row["audience"] == auth_db.audience()


def _open(old: Path) -> sqlite3.Connection:
    source = sqlite3.connect(
        f"{old.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None
    )
    try:
        source.row_factory = sqlite3.Row
        # One moment for all tables, should the older version still run.
        source.execute("BEGIN")
        source.execute("SELECT 1 FROM sqlite_master").fetchone()
    except BaseException:
        source.close()
        raise
    return source


def _refuse_other_versions(source: sqlite3.Connection) -> None:
    version = source.execute("PRAGMA user_version").fetchone()[0]
    if version < _VERSION:
        raise CopyError(
            "they were last used by a version before 0.9. Update to 0.10 first,"
            " start it once, then update to this version."
        )
    if version > _VERSION:
        raise CopyError("a version that this one doesn't know has used them.")


def _copy_table(source: sqlite3.Connection, conn: Connection, table: str) -> int:
    name = sql.Identifier(table)
    types = {
        column: kind
        for column, kind in _column_types(conn, table).items()
        if (table, column) not in _NEW
    }
    readers = [_READERS.get(kind, _as_it_is) for kind in types.values()]
    # By name: a file that was updated over the years has its columns in another
    # order, and some that nothing uses any more.
    # With the table's name, or SQLite takes a column it doesn't have for a text.
    columns = ", ".join(f'"{table}"."{column}"' for column in types)
    into = sql.SQL("COPY {} ({}) FROM STDIN").format(
        name, sql.SQL(", ").join(map(sql.Identifier, types))
    )
    with conn.cursor() as cursor, cursor.copy(into) as copy:
        for row in source.execute(f'SELECT {columns} FROM "{table}"'):
            copy.write_row(list(_converted(table, types, readers, row)))
    expected = source.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    count = sql.SQL("SELECT count(*) AS n FROM {}").format(name)
    copied = one(conn.execute(count))["n"]
    if copied != expected:
        raise CopyError(f"{table} has {expected} rows, and {copied} arrived.")
    _continue_numbers(source, conn, table)
    return int(copied)


def _column_types(conn: Connection, table: str) -> dict[str, str]:
    found = conn.execute(
        "SELECT attname AS name, format_type(atttypid, NULL) AS type"
        " FROM pg_attribute WHERE attrelid = %s::regclass"
        " AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
        (table,),
    )
    return {row["name"]: row["type"] for row in found}


def _continue_numbers(source: sqlite3.Connection, conn: Connection, table: str) -> None:
    """New rows get numbers that no row ever had, as before: the activity log
    names tokens and accounts by theirs."""
    row = source.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
    ).fetchone()
    if row is not None and row["seq"] > 0:
        conn.execute(
            "SELECT setval(pg_get_serial_sequence(%s, 'id'), %s)", (table, row["seq"])
        )


def _converted(
    table: str,
    types: dict[str, str],
    readers: list[Callable[[Any], Any]],
    row: sqlite3.Row,
) -> Iterator[Any]:
    for column, reader, value in zip(types, readers, row, strict=True):
        try:
            yield None if value is None else reader(value)
        except (TypeError, ValueError) as exc:
            raise CopyError(
                f"{table}.{column} has a value that is no {types[column]}."
            ) from exc


def _as_it_is(value: Any) -> Any:
    return value


def _time(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _text(value: Any) -> str:
    """PostgreSQL's text can't hold a NUL character."""
    return str(value).replace("\0", "")


def _json(value: str) -> Jsonb:
    return Jsonb(_clean(json.loads(value)))


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        # Nor half of a character, which JSON can write.
        return _text(value).encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    return value


def _numbers(value: str) -> list[int]:
    return [int(item) for item in json.loads(value)]


_READERS: dict[str, Callable[[Any], Any]] = {
    "boolean": bool,
    "timestamp with time zone": _time,
    "text": _text,
    "jsonb": _json,
    "bigint[]": _numbers,
}
