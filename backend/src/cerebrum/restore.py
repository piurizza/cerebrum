"""Puts the database of a backup (`backup.py`) back, while Cerebrum is stopped:

    python -m cerebrum.restore < cerebrum.tar.gz

All of it or nothing. The notes and files in the archive are only unpacked, with
`tar -xzf`. A backup of an older version is brought up to date by the next start."""

from __future__ import annotations

import argparse
import gzip
import re
import sys
import tarfile
import tempfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

import psycopg
from psycopg import sql

from cerebrum.backup import DATABASE_FOLDER, SEQUENCES
from cerebrum.database.migrate import Migration, load_migrations, migrate_in
from cerebrum.database.pool import Connection, DatabaseError, allow_long, open_pool
from cerebrum.settings import Settings, get_settings

_CREATED = re.compile(r"^CREATE (?:UNLOGGED )?TABLE (\w+)", re.MULTILINE)
_FUNCTION = re.compile(r"^CREATE FUNCTION (\w+)", re.MULTILINE)
_CHUNK = 1024 * 1024


class RestoreError(RuntimeError):
    """Nothing was changed. The message is for whoever runs the server."""


def restore(settings: Settings, archive: BinaryIO, *, replace: bool = False) -> None:
    """Fill the database from `archive`. One that is in use has to be named with
    `replace`, and is then lost."""
    url = settings.cerebrum_database_url
    pool = open_pool(url.get_secret_value().strip() if url else "")
    with pool, tempfile.TemporaryDirectory(prefix="cerebrum-") as folder:
        _unpack(archive, Path(folder))
        try:
            with pool.connection() as conn, conn.transaction():
                allow_long(conn)
                _refuse_when_running(conn)
                _make_room(conn, replace)
                _fill(conn, Path(folder))
        except psycopg.Error as exc:
            raise RestoreError(f"The database refused the backup: {exc}") from exc
        except ValueError as exc:
            raise RestoreError(f"The archive is damaged: {exc}") from exc


def _unpack(archive: BinaryIO, to: Path) -> None:
    """Only the files of the database, by their own names."""
    try:
        # Not left to `tarfile`, which doesn't look at the checksum at the end.
        with (
            gzip.open(archive) as content_of,
            tarfile.open(fileobj=content_of, mode="r|") as opened,
        ):
            for member in opened:
                name = Path(member.name)
                if name.parent != Path(DATABASE_FOLDER) or not member.isfile():
                    continue
                content = opened.extractfile(member)
                assert content is not None  # noqa: S101
                with (to / name.name).open("wb") as file:
                    while part := content.read(_CHUNK):
                        file.write(part)
            while content_of.read(_CHUNK):
                pass
    except (tarfile.TarError, zlib.error, EOFError, OSError, ValueError) as exc:
        if isinstance(exc, OSError) and exc.errno is not None:
            # Such as no space, which is not the archive's fault.
            raise RestoreError(f"The archive can't be unpacked: {exc}") from exc
        raise RestoreError(f"The archive is damaged: {exc}") from exc
    if not (to / "schema_migrations.copy").exists():
        raise RestoreError(
            "The archive has no PostgreSQL database in it. One of 0.10 or older has"
            " its accounts in auth.sqlite3: unpack it, and Cerebrum copies them when"
            " it starts with an empty database."
        )


def _refuse_when_running(conn: Connection) -> None:
    running = conn.execute(
        "SELECT 1 FROM pg_stat_activity WHERE datname = current_database()"
        " AND application_name = 'cerebrum' AND pid != pg_backend_pid() LIMIT 1"
    ).fetchone()
    if running is not None:
        raise RestoreError(
            "Cerebrum is using the database. Stop it first: docker compose stop backend"
        )


def _make_room(conn: Connection, replace: bool) -> None:
    text = "\n".join(migration.sql for migration in load_migrations())
    there = {
        row["tablename"]
        for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
        )
    }
    if "schema_migrations" in there:
        _refuse_newer(conn)
    ours = there & {*_CREATED.findall(text), "schema_migrations"}
    in_use = any(
        conn.execute(
            sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))
        ).fetchone()
        for table in ("users", "histories")
        if table in ours
    )
    if in_use and not replace:
        raise RestoreError(
            "The database has accounts or note histories already. To delete them and"
            " put the backup in their place, add --replace."
        )
    for table in ours:
        conn.execute(sql.SQL("DROP TABLE {} CASCADE").format(sql.Identifier(table)))
    for function in _FUNCTION.findall(text):
        conn.execute(
            sql.SQL("DROP FUNCTION IF EXISTS {}").format(sql.Identifier(function))
        )


def _refuse_newer(conn: Connection) -> None:
    """Its tables that this release doesn't know would stay, and be in the way of
    the next update."""
    row = conn.execute("SELECT max(version) AS version FROM schema_migrations")
    [version] = [one["version"] or 0 for one in row]
    if version > len(load_migrations()):
        raise RestoreError(
            "A newer Cerebrum has used this database. Restore the backup with that"
            " version, or into a new, empty database."
        )


def _fill(conn: Connection, folder: Path) -> None:
    applied = (folder / "schema_migrations.copy").read_text(encoding="utf-8")
    version = max((int(row.split("\t")[0]) for row in applied.splitlines()), default=0)
    known = load_migrations()
    if not 0 < version <= len(known):
        raise RestoreError(
            f"The backup is of a newer Cerebrum (its tables are at version {version},"
            f" this release knows {len(known)}). Install that version first."
        )
    migrate_in(conn, known[:version])
    tables = [
        row["name"]
        for row in conn.execute(
            # As they were made: a table comes after those it refers to.
            "SELECT relname AS name FROM pg_class WHERE relkind IN ('r', 'p')"
            " AND relnamespace = current_schema()::regnamespace ORDER BY oid"
        )
        if row["name"] == "schema_migrations" or row["name"] in _names(known)
    ]
    for table in tables:
        file = folder / f"{table}.copy"
        if not file.exists():
            raise RestoreError(f"The archive is not complete: {table} is missing.")
        name = sql.Identifier(table)
        # What the tables count by themselves is in the backup too.
        conn.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER USER").format(name))
    # Together: the rows a new database begins with refer to each other.
    everything = sql.SQL(", ").join(map(sql.Identifier, tables))
    conn.execute(sql.SQL("TRUNCATE {}").format(everything))
    for table in tables:
        name = sql.Identifier(table)
        with conn.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(name)) as rows:
            for part in _parts(folder / f"{table}.copy"):
                rows.write(part)
        conn.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER USER").format(name))
    _set_sequences(conn, tables, folder / SEQUENCES)


def _names(known: list[Migration]) -> set[str]:
    return {name for one in known for name in _CREATED.findall(one.sql)}


def _parts(file: Path) -> Iterator[bytes]:
    with file.open("rb") as opened:
        while part := opened.read(_CHUNK):
            yield part


def _set_sequences(conn: Connection, tables: list[str], file: Path) -> None:
    """So that a new row doesn't get the number of one there is, or was. Only those
    made just now, as `setval` can't be undone."""
    if not file.exists():
        raise RestoreError(f"The archive is not complete: {SEQUENCES} is missing.")
    lasts = dict(row.split("\t") for row in file.read_text("utf-8").splitlines())
    ours = conn.execute(
        "SELECT s.relname AS name, s.oid::regclass AS sequence FROM pg_class s"
        " JOIN pg_depend d ON d.objid = s.oid AND d.deptype IN ('a', 'i')"
        "  AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass"
        " JOIN pg_class t ON t.oid = d.refobjid"
        " WHERE s.relkind = 'S' AND t.relname = ANY(%s)"
        "  AND t.relnamespace = current_schema()::regnamespace",
        (tables,),
    ).fetchall()
    for row in ours:
        last = lasts.get(row["name"])
        if last is None:
            raise RestoreError(
                f"The archive is not complete: {row['name']} is missing."
            )
        # None yet.
        if last != "\\N":
            conn.execute(
                "SELECT setval(%s::regclass, %s)", (row["sequence"], int(last))
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m cerebrum.restore",
        description="Put the database of a backup back. Reads the archive from"
        " standard input.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="delete the accounts, settings and note histories the database has now",
    )
    asked = parser.parse_args()
    if sys.stdin.isatty():
        parser.error("send it the archive: ... < cerebrum-backup.tar.gz")
    try:
        restore(get_settings(), sys.stdin.buffer, replace=asked.replace)
    except (RestoreError, DatabaseError) as exc:
        sys.stderr.write(f"Nothing was changed. {exc}\n")
        return 1
    sys.stderr.write("The database is back as it was in the backup.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
