"""A copy of everything Cerebrum can't make again, while it runs:

    python -m cerebrum.backup > cerebrum.tar.gz

The archive has the folders of an install made by the install script: `vault/`
is the main vault, `vaults/<name>/` each other one, and `data/` what is kept
beside the vaults (`other/<name>/` what is kept in neither). The PostgreSQL
database is in `data/database/`, a file for each table as `COPY` writes it.
Without the search index, which is made again, and without `.env`, which this
program can't see."""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import IO, BinaryIO

import psycopg
from psycopg import sql

from cerebrum.accounts.vault_access import rule_key
from cerebrum.auth_db import AccountsStore
from cerebrum.database.pool import Connection, DatabaseError, Pool, open_pool
from cerebrum.history.worker import old_history_file
from cerebrum.index.word_index import words_folder
from cerebrum.runtime_vaults import list_removed, live_runtime_vaults, runtime_config
from cerebrum.settings import Settings, VaultConfig, get_settings

DATABASE_FOLDER = "data/database"
# The last number given out in each table.
SEQUENCES = "sequences.txt"

_SIDE_FILES = ("", "-wal", "-shm", "-journal")
# How often to try what changes during the copy.
_TRIES = 10


# A file changed this recently, in seconds, may still be being written: a save
# empties it first. How long to wait before looking again.
_JUST_CHANGED = 1
_PAUSE = 0.05
# Up to this size a file is read into memory, and beyond it into a temporary file.
_IN_MEMORY = 16 * 1024 * 1024


class _ChangingError(Exception):
    """What is copied was different at every try."""


class Backup:
    def __init__(self, settings: Settings, archive: tarfile.TarFile) -> None:
        self._settings = settings
        self._data = settings.auth_db_path.resolve().parent
        self._archive = archive
        self.problems: list[str] = []
        self._vaults = settings.vault_configs()

    def write(self) -> None:
        in_database: set[str] = set()
        try:
            url = self._settings.cerebrum_database_url
            pool = open_pool(url.get_secret_value() if url else "")
        except DatabaseError as exc:
            self.problems.append(f"the database: {exc}")
        else:
            with pool:
                in_database = _histories(pool)
                self._vaults = _vaults(self._settings, pool, self.problems)
                self._add_tables(pool)
        # An old history is written by itself, as copying its files could mix two
        # moments.
        own: set[Path] = set()
        for config in self._vaults:
            index = config.index_path.resolve()
            own |= {Path(f"{index}{end}") for end in _SIDE_FILES}
            own.add(words_folder(index))
            history = old_history_file(config)
            folder = history.parent.resolve()
            own.add(folder)
            # What 0.10 kept, until the vault's history is turned on again.
            if rule_key(config) not in in_database and history.exists():
                name = f"{self._name(folder, config.name)}/{history.name}"
                self._add_database(folder / history.name, name)
        for config in self._vaults:
            self._add_folder(config.root.resolve(), own)

    def _name(self, file: Path, owner: str) -> str:
        """The name in the archive of a file of the server. `owner` keeps two
        files apart that have the same name in different places."""
        for config in self._vaults:
            root = config.root.resolve()
            if file.is_relative_to(root):
                top = "vault" if config.is_default else f"vaults/{config.name}"
                return (Path(top) / file.relative_to(root)).as_posix()
        if file.is_relative_to(self._data):
            return f"data/{file.relative_to(self._data).as_posix()}"
        return f"other/{owner}/{file.name}"

    def _add_folder(self, folder: Path, own: set[Path]) -> None:
        if not folder.is_dir():
            self.problems.append(f"{folder} is not there")
            return
        # A file moved during the copy, from a folder still to be read to one
        # already read, is in neither: read the folders again until there is
        # nothing new.
        copied: set[Path] = set()
        for _ in range(_TRIES):
            problems: list[str] = []
            new = [file for file in _files(folder, own, problems) if file not in copied]
            if not new:
                self.problems += problems
                return
            for file in new:
                copied.add(file)
                try:
                    self._add_file(file, self._name(file, "vault"))
                except FileNotFoundError:
                    copied.discard(file)  # moved or deleted since
                except _ChangingError:
                    self.problems.append(f"{file} changed at every try")
                except OSError as exc:
                    self.problems.append(f"{file}: {exc.strerror}")
        self.problems.append(f"files that were moved in {folder} at every try")

    def _add_file(self, file: Path, name: str) -> None:
        if not stat.S_ISREG(file.lstat().st_mode):
            # A link or a folder. Nothing for a socket.
            self._archive.add(file, name, recursive=False)
            return
        # The whole content before the first byte of it goes out: the size stands
        # in front of it in the archive, and a stream can't go back.
        with tempfile.SpooledTemporaryFile(max_size=_IN_MEMORY) as content:
            for _ in range(_TRIES):
                content.seek(0)
                content.truncate()
                with file.open("rb") as opened:
                    before = os.fstat(opened.fileno())
                    shutil.copyfileobj(opened, content)
                    about = self._archive.gettarinfo(name, name, opened)
                if abs(time.time() - before.st_mtime) < _JUST_CHANGED:
                    time.sleep(_PAUSE)
                size = content.tell()
                if _state(before) == _state(file.stat()) and size == before.st_size:
                    break
            else:
                raise _ChangingError
            # Two names of one file would be a link in the archive.
            about.type, about.linkname, about.size = tarfile.REGTYPE, "", size
            content.seek(0)
            self._archive.addfile(about, content)

    def _add_tables(self, pool: Pool) -> None:
        """Every table, all as of one moment."""
        try:
            with pool.connection() as conn:
                conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                with conn.transaction():
                    # What reads the archive may be slow, and the connection waits.
                    conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
                    tables = conn.execute(
                        "SELECT tablename FROM pg_tables"
                        " WHERE schemaname = current_schema() ORDER BY tablename"
                    ).fetchall()
                    for table in (row["tablename"] for row in tables):
                        command = sql.SQL("COPY {} TO STDOUT")
                        self._add_rows(
                            conn,
                            command.format(sql.Identifier(table)),
                            f"{table}.copy",
                        )
                    # After the tables: a number given out meanwhile is higher.
                    self._add_rows(
                        conn,
                        sql.SQL(
                            "COPY (SELECT sequencename, last_value FROM pg_sequences"
                            " WHERE schemaname = current_schema()) TO STDOUT"
                        ),
                        SEQUENCES,
                    )
        except (psycopg.Error, OSError) as exc:
            self.problems.append(f"the database: {exc}")

    def _add_rows(
        self, conn: Connection, command: sql.SQL | sql.Composed, name: str
    ) -> None:
        with tempfile.SpooledTemporaryFile(_IN_MEMORY) as content:
            with conn.cursor().copy(command) as rows:
                for part in rows:
                    content.write(part)
            self._add_own(content, f"{DATABASE_FOLDER}/{name}")

    def _add_database(self, file: Path, name: str) -> None:
        """A copy as of one moment, whatever is being written."""
        try:
            content = _database_copy(file)
        except (sqlite3.Error, OSError) as exc:
            self.problems.append(f"{file}: {exc}")
            return
        with content:
            self._add_own(content, name)

    def _add_own(self, content: IO[bytes], name: str) -> None:
        about = tarfile.TarInfo(name)
        about.size, about.mode = content.seek(0, os.SEEK_END), 0o600
        about.mtime = int(time.time())
        about.uid, about.gid = os.getuid(), os.getgid()
        content.seek(0)
        self._archive.addfile(about, content)


def _database_copy(file: Path) -> BinaryIO:
    uri = f"{file.as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        if file.stat().st_size <= _IN_MEMORY:
            return io.BytesIO(db.serialize())
        # A history can be larger than the memory.
        with tempfile.NamedTemporaryFile(prefix="cerebrum-") as copy:
            with closing(sqlite3.connect(copy.name)) as to:
                db.backup(to)
            # Readable until it is closed, though it has no name any more.
            return open(copy.name, "rb")


def _state(file: os.stat_result) -> tuple[int, int, int]:
    return file.st_ino, file.st_size, file.st_mtime_ns


def _histories(pool: Pool) -> set[str]:
    """The vaults whose history is in the database."""
    try:
        with pool.connection() as conn:
            rows = conn.execute("SELECT vault FROM histories").fetchall()
    except psycopg.Error:
        # Without its tables, which `_add_tables` reports.
        return set()
    return {row["vault"] for row in rows}


def _vaults(settings: Settings, pool: Pool, problems: list[str]) -> list[VaultConfig]:
    """Those of the settings and those made in the app. A removed one too, while
    its folder is there: it can still be restored in the app."""
    configs = settings.vault_configs()
    accounts = AccountsStore(pool)
    try:
        names = list(live_runtime_vaults(accounts))
        removed = [vault.name for vault in list_removed(accounts)]
    except psycopg.Error as exc:
        problems.append(f"the vaults made in the app: {exc}")
        return configs
    base = settings.cerebrum_vaults_dir
    if base is None:
        problems += [
            f"the vault {name}: CEREBRUM_VAULTS_DIR is not set" for name in names
        ]
        return configs
    names += [name for name in removed if (base / name).is_dir()]
    taken = {config.name for config in configs}
    return configs + [
        runtime_config(settings, base, name) for name in names if name not in taken
    ]


def _files(folder: Path, but: set[Path], problems: list[str]) -> Iterator[Path]:
    """Every file, link and folder in `folder`, except those in `but`."""

    def unreadable(exc: OSError) -> None:
        problems.append(f"{exc.filename}: {exc.strerror}")

    for above, folders, files in os.walk(folder, onerror=unreadable):
        here = Path(above)
        folders[:] = [name for name in folders if here / name not in but]
        yield from (here / name for name in folders)
        yield from (here / name for name in files if here / name not in but)


def back_up(settings: Settings, target: BinaryIO) -> list[str]:
    """Write the archive to `target`, and say what is missing in it."""
    # A stream, as standard output can't go back.
    with tarfile.open(fileobj=target, mode="w|gz") as archive:
        backup = Backup(settings, archive)
        backup.write()
    return backup.problems


def main() -> int:
    if sys.stdout.isatty():
        sys.stderr.write(
            "This writes an archive. Send it to a file: "
            "python -m cerebrum.backup > cerebrum.tar.gz\n"
        )
        return 2
    problems = back_up(get_settings(), sys.stdout.buffer)
    for problem in problems:
        sys.stderr.write(f"Not in the backup: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
