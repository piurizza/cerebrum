"""The connections to PostgreSQL, shared by every request."""

from __future__ import annotations

import logging
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger(__name__)

type Connection = psycopg.Connection[DictRow]
type Pool = ConnectionPool[Connection]

# 16 is the oldest the tests run on.
_OLDEST_VERSION = 16
# PostgreSQL takes 100 connections unless told otherwise, from every process of
# the server together.
_MOST_CONNECTIONS = 10
# How long to wait at startup for a database that is starting too.
_STARTUP_SECONDS = 30.0
_CONNECT_SECONDS = 10


class DatabaseError(RuntimeError):
    """The database can't be used. The message is for whoever runs the server."""


def open_pool(url: str, *, wait_seconds: float = _STARTUP_SECONDS) -> Pool:
    """Connections to the database at `url`, once it answers and can hold
    Cerebrum's data. Used as `with pool.connection() as conn:`, which is one
    transaction: committed at its end, undone if it raises."""
    parts = _parse(url)
    where = _describe(parts)
    pool: Pool = ConnectionPool(
        url,
        min_size=1,
        max_size=_MOST_CONNECTIONS,
        open=False,
        name="cerebrum",
        # A connection that a restart of the database cut is replaced, instead
        # of failing the request that gets it.
        check=ConnectionPool.check_connection,
        configure=_use_utc,
        kwargs=_connection_options(parts),
    )
    try:
        try:
            pool.open(wait=True, timeout=wait_seconds)
        except PoolTimeout as exc:
            raise DatabaseError(
                f"No connection to PostgreSQL at {where} in {wait_seconds:g} seconds."
                " The warnings above say why. Check CEREBRUM_DATABASE_URL."
            ) from exc
        with pool.connection() as conn:
            _require_usable(conn, where)
    except BaseException:
        pool.close()
        raise
    logger.info("connected to PostgreSQL at %s", where)
    return pool


def _connection_options(parts: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {"row_factory": dict_row, "application_name": "cerebrum"}
    if "connect_timeout" not in parts:
        # Less than the wait at startup, so that the reason gets logged.
        options["connect_timeout"] = _CONNECT_SECONDS
    return options


def _use_utc(conn: Connection) -> None:
    """Times are kept and read in UTC; the apps show them in local time. Not as
    a connection option: PgBouncer refuses those."""
    conn.execute("SET TIME ZONE 'UTC'")
    conn.commit()


def _require_usable(conn: Connection, where: str) -> None:
    version = conn.info.server_version // 10000
    if version < _OLDEST_VERSION:
        raise DatabaseError(
            f"PostgreSQL at {where} is version {version}."
            f" Cerebrum needs {_OLDEST_VERSION} or newer."
        )
    encoding = conn.info.parameter_status("server_encoding")
    if encoding != "UTF8":
        raise DatabaseError(
            f"The database at {where} stores text as {encoding}, which can't hold"
            " every note. Create it with ENCODING 'UTF8'."
        )


def _parse(url: str) -> dict[str, Any]:
    """The parts of `url`. One whose password would end up in another part is
    refused here, before any message can name that part."""
    try:
        parts = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        parts = {}
    named = [str(parts.get(key, "")) for key in ("host", "hostaddr", "dbname")]
    ports = str(parts.get("port", "")).split(",")
    if (
        not parts
        or any("@" in part for part in named)
        or not all(port.isdigit() or not port for port in ports)
    ):
        # Without the parser's own message, which can repeat the password too.
        raise DatabaseError(
            "CEREBRUM_DATABASE_URL is not a PostgreSQL address, such as"
            " postgresql://user:password@host:5432/cerebrum. In the password, write"
            " characters like @ : / % percent-encoded (@ is %40)."
        ) from None
    return parts


def _describe(parts: dict[str, Any]) -> str:
    """The server and database, without the password or the user."""
    host = parts.get("host") or parts.get("hostaddr") or "the default host"
    port = f":{parts['port']}" if parts.get("port") else ""
    return f"{host}{port}/{parts.get('dbname') or 'the default database'}"
