"""The connections to PostgreSQL, shared by every request."""

from __future__ import annotations

import logging
import selectors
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
_MOST_TOGETHER = 80
# How long to wait at startup for a database that is starting too.
_STARTUP_SECONDS = 30.0
_CONNECT_SECONDS = 10
# How long a request waits for a connection, when all are in use or the database
# is gone.
_REQUEST_SECONDS = 5.0
# How long a change waits for the one before it. Without an end, one that hangs
# would hold up all others.
_LOCK_SECONDS = 30
# A connection whose other end is gone without a word, such as after a power cut,
# is given up after about as long.
_KEEPALIVES = {
    "keepalives_idle": 15,
    "keepalives_interval": 5,
    "keepalives_count": 3,
    "tcp_user_timeout": 30_000,
}


class DatabaseError(RuntimeError):
    """The database can't be used. The message is for whoever runs the server."""


def open_pool(
    url: str, *, wait_seconds: float = _STARTUP_SECONDS, processes: int = 1
) -> Pool:
    """Connections to the database at `url`, once it answers and can hold
    Cerebrum's data. A statement by itself may only read. What writes does so in
    a transaction: `with pool.connection() as conn, conn.transaction():`."""
    parts = _parse(url)
    where = _describe(parts)
    pool: Pool = ConnectionPool(
        url,
        min_size=1,
        max_size=min(_MOST_CONNECTIONS, _MOST_TOGETHER // processes),
        timeout=_REQUEST_SECONDS,
        open=False,
        name="cerebrum",
        check=_check,
        configure=_prepare,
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
        # From here on: the pool waits longer after each failure, and would still be
        # waiting long after the database is back.
        pool.reconnect_timeout = _REQUEST_SECONDS
        with pool.connection() as conn:
            _require_usable(conn, where)
    except BaseException:
        pool.close()
        raise
    logger.info("connected to PostgreSQL at %s", where)
    return pool


def _connection_options(parts: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {"row_factory": dict_row, "application_name": "cerebrum"}
    options |= {name: _KEEPALIVES[name] for name in _KEEPALIVES.keys() - parts.keys()}
    if "connect_timeout" not in parts:
        # Less than the wait at startup, so that the reason gets logged.
        options["connect_timeout"] = _CONNECT_SECONDS
    return options


def _check(conn: Connection) -> None:
    """Raises for a connection that a restart of the database cut, which the pool
    then replaces instead of failing the request that gets it. The database sends
    nothing on an idle one until it ends it, so only then is it asked."""
    # Not `select.select`: it can't look at the 1025th file that is open.
    with selectors.DefaultSelector() as waiting:
        waiting.register(conn, selectors.EVENT_READ)
        has_news = bool(waiting.select(0))
    if has_news:
        ConnectionPool.check_connection(conn)


def _prepare(conn: Connection) -> None:
    """Not as connection options: PgBouncer refuses those."""
    # So that a read takes one trip to the database, without a BEGIN and COMMIT.
    conn.autocommit = True
    # Times are kept and read in UTC; the apps show them in local time.
    conn.execute("SET TIME ZONE 'UTC'")
    # The only one psycopg can read times in, whatever the server's own is.
    conn.execute("SET datestyle = 'ISO'")
    conn.execute("SET default_transaction_read_only = on")
    conn.execute(
        f"SET lock_timeout = '{_LOCK_SECONDS}s';"
        f" SET idle_in_transaction_session_timeout = '{_LOCK_SECONDS}s'"
    )
    # Those of `conn.transaction()`, whatever the database's own defaults are.
    conn.read_only = False
    conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED


def allow_long(conn: Connection) -> None:
    """This transaction may take hours, whatever the server's own limits are."""
    conn.execute(
        "SET LOCAL statement_timeout = 0;"
        " SET LOCAL idle_in_transaction_session_timeout = 0"
    )
    if conn.info.server_version >= 170000:
        conn.execute("SET LOCAL transaction_timeout = 0")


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
            " characters like @ : / % percent-encoded (@ is %40). With the database"
            " that comes with Cerebrum, make CEREBRUM_DATABASE_PASSWORD only"
            " letters and digits."
        ) from None
    return parts


def _describe(parts: dict[str, Any]) -> str:
    """The server and database, without the password or the user."""
    host = parts.get("host") or parts.get("hostaddr") or "the default host"
    port = f":{parts['port']}" if parts.get("port") else ""
    return f"{host}{port}/{parts.get('dbname') or 'the default database'}"
