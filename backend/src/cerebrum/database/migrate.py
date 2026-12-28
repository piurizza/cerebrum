"""Brings the tables to the version this release works with.

Each change is a file `migrations/NNNN_name.sql`, numbered from 0001 without
gaps. A file that a release has run is never edited: a later file changes what
it made."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

from cerebrum.database.pool import Connection, DatabaseError, Pool

logger = logging.getLogger(__name__)

_FOLDER = Path(__file__).parent / "migrations"
_FILE_NAME = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")
# Any number that no other use of the database takes: the bytes of "cerebrum".
_LOCK = 0x636572656272756D

_CREATE_LIST = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version    integer PRIMARY KEY,
        name       text NOT NULL,
        applied_at timestamptz NOT NULL DEFAULT now()
    )
"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def load_migrations(folder: Path = _FOLDER) -> list[Migration]:
    found = []
    for path in sorted(folder.glob("*.sql")):
        match = _FILE_NAME.fullmatch(path.name)
        if match is None:
            raise ValueError(f"{path.name} is not named like 0001_what_it_does.sql")
        sql = path.read_text(encoding="utf-8")
        found.append(Migration(int(match[1]), match[2], sql))
    versions = [migration.version for migration in found]
    if versions != list(range(1, len(found) + 1)):
        raise ValueError(f"migrations must be numbered 1, 2, 3...: {versions}")
    return found


def migrate(pool: Pool, migrations: list[Migration] | None = None) -> None:
    """Run the changes the database doesn't have yet, in one transaction: a
    failure leaves it as it was. Of several processes that start together, one
    runs them and the others wait for it."""
    known = load_migrations() if migrations is None else migrations
    with pool.connection() as conn, conn.transaction():
        # However long the other process takes.
        conn.execute("SET LOCAL lock_timeout = 0")
        # Held until the transaction ends. Before the table is made: two
        # `CREATE TABLE IF NOT EXISTS` at once can fail.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
        try:
            conn.execute(_CREATE_LIST)
        except psycopg.errors.InsufficientPrivilege as exc:
            raise DatabaseError(
                "The user in CEREBRUM_DATABASE_URL may not create tables. Make it the"
                " owner of the database, or as the owner run:"
                f' GRANT CREATE ON SCHEMA public TO "{conn.info.user}";'
            ) from exc
        _apply(conn, known)


def migrate_in(conn: Connection, known: list[Migration]) -> None:
    """The same for a caller that nobody else gets in the way of."""
    conn.execute(_CREATE_LIST)
    _apply(conn, known)


def _apply(conn: Connection, known: list[Migration]) -> None:
    current = _version(conn)
    if current > len(known):
        raise DatabaseError(
            f"A newer Cerebrum has used this database (its tables are at version"
            f" {current}, this release knows {len(known)}). Start that version"
            " again, or empty the database and restore a backup from before the update."
        )
    for migration in known[current:]:
        logger.info("database change %04d %s", migration.version, migration.name)
        # Bytes, as the file is ours and not text put together here.
        conn.execute(migration.sql.encode())
        conn.execute(
            "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
            (migration.version, migration.name),
        )


def _version(conn: Connection) -> int:
    row = conn.execute(
        "SELECT coalesce(max(version), 0) AS version FROM schema_migrations"
    ).fetchone()
    assert row is not None
    version: int = row["version"]
    return version
