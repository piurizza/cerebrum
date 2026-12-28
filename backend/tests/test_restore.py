"""`python -m cerebrum.restore`, with what `python -m cerebrum.backup` writes."""

from __future__ import annotations

import errno
import gzip
import io
import os
import subprocess
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr

from cerebrum import backup
from cerebrum.database.migrate import load_migrations, migrate
from cerebrum.database.pool import allow_long, open_pool
from cerebrum.history import recorder
from cerebrum.notes.service import write_note
from cerebrum.restore import RestoreError, restore
from cerebrum.settings import Settings
from tests.accounts_sql import run
from tests.postgres_support import attach_history, connect_accounts, new_database


@pytest.fixture(name="settings")
def _settings(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    # Not the one that makes a database.
    monkeypatch.setattr(backup, "open_pool", open_pool)
    return Settings.model_validate(
        {
            "cerebrum_vault_path": vault,
            "cerebrum_vaults_dir": tmp_path / "vaults",
            "cerebrum_auth_db_path": tmp_path / "state" / "auth.sqlite3",
            "auth_jwt_secret": "x" * 32,
            "auth_setup_token": "y" * 32,
        }
    )


@pytest.fixture(name="empty")
def _empty(settings: Settings) -> Iterator[Settings]:
    """The settings of a server with a database that has nothing in it."""
    with new_database() as url:
        yield settings.model_copy(update={"cerebrum_database_url": SecretStr(url)})


def _url(settings: Settings) -> str:
    assert settings.cerebrum_database_url is not None
    return settings.cerebrum_database_url.get_secret_value()


def _backup(settings: Settings) -> bytes:
    archive = io.BytesIO()
    assert not backup.back_up(settings, archive)
    return archive.getvalue()


def _tables(archive: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(archive)) as opened:
        return {
            member.name: content.read()
            for member in opened
            if member.name.startswith("data/database/")
            and (content := opened.extractfile(member)) is not None
        }


def _without(archive: bytes, name: str) -> bytes:
    changed = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(archive)) as opened,
        tarfile.open(fileobj=changed, mode="w:gz") as to,
    ):
        for member in opened:
            if member.name != f"data/database/{name}":
                to.addfile(member, opened.extractfile(member))
    return changed.getvalue()


@pytest.fixture(name="archive")
def _archive(settings: Settings, vault: Path, tmp_path: Path) -> bytes:
    """Of a server with accounts, a vault and a history."""
    accounts = connect_accounts()
    with accounts.writing() as conn:
        for name in ("ann", "bob", "gone"):
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at)"
                " VALUES (%s, 'x', now())",
                (name,),
            )
        conn.execute(
            "UPDATE users SET kind = 'agent', responsible_user_id = 2 WHERE id = 1"
        )
        conn.execute("DELETE FROM users WHERE username = 'gone'")
        conn.execute(
            "INSERT INTO vaults (key, source, created_at, created_by)"
            " VALUES ('team', 'runtime', now(), 1)"
        )
        conn.execute("UPDATE instance_settings SET token_max_days = 7")
    (tmp_path / "vaults" / "team").mkdir(parents=True)
    attach_history(vault)
    write_note(vault, "a.md", "first\twith\\nodd \\ text")
    write_note(vault, "a.md", "second")
    recorder.detach(vault)
    return _backup(settings)


def _restore(settings: Settings, archive: bytes, *, replace: bool = False) -> None:
    restore(settings, io.BytesIO(archive), replace=replace)


def test_the_database_is_as_it_was(empty: Settings, archive: bytes) -> None:
    _restore(empty, archive)
    assert _tables(_backup(empty)) == _tables(archive)
    with psycopg.connect(_url(empty)) as conn:
        # Not 3, which an account had that is gone.
        new = conn.execute(
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('new', 'x', now()) RETURNING id"
        ).fetchone()
        assert new == (4,)
        before = conn.execute("SELECT changes FROM instance").fetchone()
        conn.execute("UPDATE instance_settings SET token_max_days = 8")
        after = conn.execute("SELECT changes FROM instance").fetchone()
        assert before is not None and after == (before[0] + 1,)


def test_a_database_in_use_is_only_replaced_when_asked(
    empty: Settings, archive: bytes
) -> None:
    _restore(empty, archive)
    with psycopg.connect(_url(empty)) as conn:
        conn.execute("UPDATE users SET username = 'other' WHERE id = 1")
        conn.execute("CREATE TABLE not_ours (x int)")
    with pytest.raises(RestoreError, match="--replace"):
        _restore(empty, archive)
    with psycopg.connect(_url(empty)) as conn:
        names = conn.execute("SELECT username FROM users ORDER BY id").fetchall()
        assert names == [("other",), ("bob",)]
    _restore(empty, archive, replace=True)
    with psycopg.connect(_url(empty)) as conn:
        names = conn.execute("SELECT username FROM users ORDER BY id").fetchall()
        assert names == [("ann",), ("bob",)]
        assert conn.execute("SELECT * FROM not_ours").fetchall() == []


def test_one_that_was_never_used_needs_no_replace(
    empty: Settings, archive: bytes
) -> None:
    with open_pool(_url(empty)) as pool:
        migrate(pool)
    _restore(empty, archive)
    assert _tables(_backup(empty)) == _tables(archive)


def test_a_bad_archive_changes_nothing(empty: Settings, archive: bytes) -> None:
    _restore(empty, archive)
    before = _tables(_backup(empty))
    raw = gzip.decompress(archive)
    broken = {
        "is damaged": archive[: len(archive) // 2],
        # The checksum at the end.
        "CRC check failed": archive[:-6] + bytes([archive[-6] ^ 1]) + archive[-5:],
        "invalid literal": gzip.compress(raw.replace(b"\n4\tchanges", b"\nx\tchanges")),
        "users_id_seq is missing": gzip.compress(
            raw.replace(b"users_id_seq\t", b"other_id_seq\t")
        ),
        "no PostgreSQL": _without(archive, "schema_migrations.copy"),
        "proposals is missing": _without(archive, "proposals.copy"),
        "sequences.txt is missing": _without(archive, "sequences.txt"),
        "newer Cerebrum": gzip.compress(raw.replace(b"\n4\tchanges", b"\n9\tchanges")),
        "refused the backup": gzip.compress(raw.replace(b"\tann\t", b"\tbob\t")),
    }
    for message, one in broken.items():
        with pytest.raises(RestoreError, match=message):
            _restore(empty, one, replace=True)
        assert _tables(_backup(empty)) == before, message


def test_what_a_newer_version_used_stays(empty: Settings, archive: bytes) -> None:
    _restore(empty, archive)
    with psycopg.connect(_url(empty)) as conn:
        conn.execute("INSERT INTO schema_migrations (version, name) VALUES (5, 'new')")
    with pytest.raises(RestoreError, match="newer Cerebrum has used"):
        _restore(empty, archive, replace=True)


def test_a_full_disk_is_not_the_archives_fault(
    empty: Settings, archive: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object, **__: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(Path, "open", full)
    with pytest.raises(RestoreError, match="can't be unpacked.*No space left"):
        _restore(empty, archive)


def test_other_tables_of_the_database(empty: Settings) -> None:
    with open_pool(_url(empty)) as pool:
        migrate(pool)
    with psycopg.connect(_url(empty)) as conn:
        conn.execute("CREATE TABLE other (id serial, x int)")
        conn.execute("INSERT INTO other (x) VALUES (1)")
    archive = _backup(empty)
    with psycopg.connect(_url(empty)) as conn:
        conn.execute("INSERT INTO other (x) VALUES (2)")
    _restore(empty, archive)
    with psycopg.connect(_url(empty)) as conn:
        conn.execute("INSERT INTO other (x) VALUES (3)")
        ids = conn.execute("SELECT id FROM other ORDER BY id").fetchall()
        assert ids == [(1,), (2,), (3,)]
    # Into one without them.
    with new_database() as url:
        _restore(
            empty.model_copy(update={"cerebrum_database_url": SecretStr(url)}), archive
        )


def test_no_limit_of_the_server_cuts_it_off(empty: Settings) -> None:
    limits = ["statement_timeout", "idle_in_transaction_session_timeout"]
    with psycopg.connect(_url(empty)) as conn:
        if conn.info.server_version >= 170000:
            limits.append("transaction_timeout")
        for limit in limits:
            command = f'ALTER DATABASE "{conn.info.dbname}" SET {limit} = 60000'
            conn.execute(command.encode())
    with (
        open_pool(_url(empty)) as pool,
        pool.connection() as conn,
        conn.transaction(),
    ):
        allow_long(conn)
        for limit in limits:
            row = conn.execute(f"SHOW {limit}".encode()).fetchone()
            assert row == {limit: "0"}


def test_a_backup_of_an_older_version(empty: Settings) -> None:
    known = load_migrations()
    with new_database() as url:
        old = empty.model_copy(update={"cerebrum_database_url": SecretStr(url)})
        with open_pool(url) as pool:
            migrate(pool, known[:3])
            with pool.connection() as conn, conn.transaction():
                conn.execute(
                    "INSERT INTO users (username, password_hash, created_at)"
                    " VALUES ('ann', 'x', now())"
                )
        archive = io.BytesIO()
        # It has no vaults made in the app to ask for, which is said.
        backup.back_up(old, archive)
    _restore(empty, archive.getvalue())
    with open_pool(_url(empty)) as pool:
        migrate(pool)
        with pool.connection() as conn:
            assert conn.execute("SELECT username FROM users").fetchall() == [
                {"username": "ann"}
            ]
            assert conn.execute("SELECT changes FROM instance").fetchone()


def test_a_running_server_is_not_restored_under(
    settings: Settings, archive: bytes
) -> None:
    accounts = connect_accounts()
    with pytest.raises(RestoreError, match="Stop it first"):
        _restore(settings, archive, replace=True)
    [row] = run(accounts, "SELECT count(*) AS n FROM users").fetchall()
    assert row["n"] == 2


def test_the_command(empty: Settings, archive: bytes) -> None:
    env = {
        **os.environ,
        "CEREBRUM_VAULT_PATH": str(empty.cerebrum_vault_path),
        "CEREBRUM_DATABASE_URL": _url(empty),
        "PYTHONPATH": os.pathsep.join(sys.path),
    }

    def command(*options: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-m", "cerebrum.restore", *options],
            input=archive,
            env=env,
            capture_output=True,
            timeout=60,
            check=False,
        )

    done = command()
    assert done.returncode == 0, done.stderr
    assert b"as it was in the backup" in done.stderr
    refused = command()
    assert refused.returncode == 1
    assert refused.stderr.startswith(b"Nothing was changed. The database has accounts")
    assert command("--replace").returncode == 0
