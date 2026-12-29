"""The PostgreSQL connections and the versioned changes to its tables."""

from __future__ import annotations

import os
import resource
import secrets
import socket
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from cerebrum.database.migrate import Migration, load_migrations, migrate
from cerebrum.database.pool import DatabaseError, Pool, open_pool
from cerebrum.main import create_app
from cerebrum.settings import get_settings
from tests.postgres_support import TestDatabases, new_database

ONE = Migration(1, "one", "CREATE TABLE one (n int); INSERT INTO one VALUES (1);")
TWO = Migration(2, "two", "ALTER TABLE one ADD COLUMN text text DEFAULT '100%';")
_WAITS = ("lock_timeout", "idle_in_transaction_session_timeout")
BROKEN = Migration(3, "broken", "CREATE TABLE three (n int); SELECT nothing_here;")


@pytest.fixture
def pool(database_url: str) -> Iterator[Pool]:
    opened = open_pool(database_url)
    yield opened
    opened.close()


def _versions(pool: Pool) -> list[int]:
    with pool.connection() as conn:
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version")
        return [row["version"] for row in rows]


def _tables(pool: Pool) -> set[str]:
    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
        return {row["tablename"] for row in rows}


# --- connections ---------------------------------------------------------


def test_a_transaction_is_undone_and_nothing_is_written_outside_one(pool: Pool) -> None:
    migrate(pool, [ONE])
    with (
        pytest.raises(ZeroDivisionError),
        pool.connection() as conn,
        conn.transaction(),
    ):
        conn.execute("DELETE FROM one")
        _ = 1 / 0
    refused = psycopg.errors.ReadOnlySqlTransaction
    with pytest.raises(refused), pool.connection() as conn:
        conn.execute("DELETE FROM one")
    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM one").fetchone() == {"n": 1}


def test_times_are_read_in_utc_whatever_the_database_says(
    pool: Pool, database_url: str
) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        name = conn.info.dbname
        conn.execute(f"ALTER DATABASE \"{name}\" SET timezone = 'Asia/Tokyo'".encode())
        conn.execute(f"ALTER DATABASE \"{name}\" SET datestyle = 'German'".encode())
    second = open_pool(database_url)
    try:
        for each in (pool, second):
            with each.connection() as conn:
                row = conn.execute(
                    "SELECT '2026-12-27 01:00+09'::timestamptz AS at"
                ).fetchone()
            assert row is not None
            assert row["at"] == datetime(2026, 12, 26, 16, tzinfo=UTC)
            assert row["at"].utcoffset().total_seconds() == 0
    finally:
        second.close()


def test_a_request_after_the_database_cut_the_connections_works(
    pool: Pool, database_url: str
) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        cut = conn.execute(
            "SELECT count(pg_terminate_backend(pid, 5000)) FROM pg_stat_activity"
            " WHERE application_name = 'cerebrum' AND datname = current_database()"
        ).fetchone()
    assert cut is not None
    assert cut[0] >= 1
    with pool.connection() as conn:
        assert conn.execute("SELECT 1 AS n").fetchone() == {"n": 1}


def test_a_database_that_is_back_is_used_soon(pool: Pool) -> None:
    # The pool tries again ever more slowly, until it gives up.
    assert pool.reconnect_timeout <= 5


def test_a_connection_works_with_a_thousand_open_files(database_url: str) -> None:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 4096), hard))
    opened: list[int] = []
    try:
        while not opened or opened[-1] < 1100:
            opened.append(os.open(os.devnull, os.O_RDONLY))
        with open_pool(database_url, wait_seconds=5) as pool, pool.connection() as conn:
            assert conn.fileno() > 1023
    finally:
        for file in opened:
            os.close(file)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_nobody_waits_for_ever_for_a_lock(pool: Pool) -> None:
    with pool.connection() as conn:
        waits = [conn.execute(f"SHOW {name}").fetchone() for name in _WAITS]
    assert waits == [{name: "30s"} for name in _WAITS]


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://me:sec%ret@db/cerebrum",
        "postgresql://me:x@db/cerebrum?sec%72et=1",
        "not an address, secret",
        # Read as another part of the address.
        "postgresql://me:12/secret@db/cerebrum",
        "postgresql://me:sec/ret@db/cerebrum",
        "postgresql://me:12@secret@db/cerebrum",
    ],
)
def test_a_wrong_address_is_refused_without_repeating_it(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(DatabaseError, match="percent-encoded") as refused:
        open_pool(url)
    assert "sec" not in str(refused.value)
    assert refused.value.__cause__ is None
    assert not caplog.records


def test_a_server_that_never_answers_is_named_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("cerebrum.database.pool._CONNECT_SECONDS", 2)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        with pytest.raises(DatabaseError, match=f":{port}/notes"):
            open_pool(f"postgresql://me:hush@127.0.0.1:{port}/notes", wait_seconds=3)
    assert "timeout" in caplog.text
    assert "hush" not in caplog.text


def test_the_options_in_the_address_are_kept(database_url: str) -> None:
    pool = open_pool(make_conninfo(database_url, options="-c search_path=elsewhere"))
    try:
        with pool.connection() as conn:
            row = conn.execute("SHOW search_path").fetchone()
        assert row == {"search_path": "elsewhere"}
    finally:
        pool.close()


def test_no_answer_names_the_server_and_not_the_password() -> None:
    with pytest.raises(DatabaseError, match=r"127\.0\.0\.1:1/notes") as refused:
        open_pool("postgresql://me:hush@127.0.0.1:1/notes", wait_seconds=0.2)
    assert "hush" not in str(refused.value)


def test_a_database_that_is_not_utf8_is_refused() -> None:
    options = "TEMPLATE template0 ENCODING 'LATIN1' LOCALE 'C'"
    with new_database(options) as url, pytest.raises(DatabaseError, match="LATIN1"):
        open_pool(url)


def test_an_old_postgresql_is_refused(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cerebrum.database.pool._OLDEST_VERSION", 99)
    with pytest.raises(DatabaseError, match="needs 99 or newer"):
        open_pool(database_url)


# --- changes to the tables -----------------------------------------------


def test_changes_run_once_and_in_order(pool: Pool) -> None:
    migrate(pool, [ONE])
    migrate(pool, [ONE, TWO])
    migrate(pool, [ONE, TWO])
    assert _versions(pool) == [1, 2]
    with pool.connection() as conn:
        rows = conn.execute("SELECT * FROM one").fetchall()
    assert rows == [{"n": 1, "text": "100%"}]


def test_a_change_that_fails_leaves_the_database_as_it_was(pool: Pool) -> None:
    migrate(pool, [ONE])
    with pytest.raises(psycopg.errors.UndefinedColumn):
        migrate(pool, [ONE, TWO, BROKEN])
    assert _versions(pool) == [1]
    assert _tables(pool) == {"schema_migrations", "one"}


def test_an_older_release_refuses_a_newer_database(pool: Pool) -> None:
    migrate(pool, [ONE, TWO])
    with pytest.raises(DatabaseError, match="newer Cerebrum"):
        migrate(pool, [ONE])
    assert _versions(pool) == [1, 2]


@pytest.mark.parametrize("isolation", ["read committed", "repeatable read"])
def test_processes_that_start_together_run_each_change_once(
    database_url: str, isolation: str
) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(
            f'ALTER DATABASE "{conn.info.dbname}"'
            f" SET default_transaction_isolation = '{isolation}'".encode()
        )
    pools = [open_pool(database_url) for _ in range(6)]
    start = threading.Barrier(len(pools))
    slow = Migration(2, "slow", "SELECT pg_sleep(0.2); INSERT INTO one VALUES (2);")

    def run(pool: Pool) -> None:
        start.wait()
        migrate(pool, [ONE, slow])

    try:
        with ThreadPoolExecutor(len(pools)) as threads:
            list(threads.map(run, pools))
        with pools[0].connection() as conn:
            rows = conn.execute("SELECT n FROM one ORDER BY n").fetchall()
        assert rows == [{"n": 1}, {"n": 2}]
    finally:
        for pool in pools:
            pool.close()


def test_a_user_who_may_not_create_tables_is_told_what_to_do(
    database_url: str,
) -> None:
    user = f"cerebrum_test_{secrets.token_hex(4)}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {user} LOGIN PASSWORD 'x'".encode())
        try:
            pool = open_pool(make_conninfo(database_url, user=user, password="x"))
            with pytest.raises(DatabaseError, match=f'GRANT CREATE .* "{user}"'):
                migrate(pool)
            pool.close()
        finally:
            conn.execute(f"DROP ROLE {user}".encode())


def test_the_changes_of_this_release_run(pool: Pool) -> None:
    migrate(pool)
    assert _versions(pool) == [m.version for m in load_migrations()]


@pytest.mark.parametrize(
    "names",
    [["0002_a.sql"], ["0001_a.sql", "0003_b.sql"], ["0001_a.sql", "0001_b.sql"]],
)
def test_changes_must_be_numbered_without_gaps(
    tmp_path: Path, names: list[str]
) -> None:
    for name in names:
        (tmp_path / name).write_text("SELECT 1;")
    with pytest.raises(ValueError, match="numbered"):
        load_migrations(tmp_path)


def test_a_change_with_another_name_is_refused(tmp_path: Path) -> None:
    (tmp_path / "1-users.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError, match="1-users.sql"):
        load_migrations(tmp_path)


# --- the server ----------------------------------------------------------


@pytest.fixture
def start(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], None]]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))

    def run(url: str) -> None:
        monkeypatch.setenv("CEREBRUM_DATABASE_URL", url)
        get_settings.cache_clear()
        app = create_app()
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            assert _versions(app.state.database)
        assert app.state.database.closed

    yield run
    get_settings.cache_clear()


def test_the_server_opens_the_database_and_closes_it(
    start: Callable[[str], None], databases: TestDatabases
) -> None:
    start(databases.main)


def test_without_an_address_the_server_says_what_to_set(
    start: Callable[[str], None],
) -> None:
    with pytest.raises(DatabaseError, match="CEREBRUM_DATABASE_URL"):
        start(" ")
