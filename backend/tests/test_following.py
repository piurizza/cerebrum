"""What one server process changes, the others follow (`following.py`)."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast

import httpx2 as httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum import runtime_vaults
from cerebrum.index.index_file import IndexFile
from cerebrum.settings_store import current_settings
from tests.accounts_sql import run
from tests.index_support import index_sql
from tests.postgres_support import connect_accounts
from tests.server_processes import servers
from tests.test_runtime_vaults import (  # noqa: F401  # pylint: disable=unused-import
    admin,
    vaults_dir,
)

_PASSWORD = "correct horse battery"


@pytest.fixture(name="two")
def _two(tmp_path: Path, vault: Path) -> Iterator[list[httpx.Client]]:
    """An admin's clients of two servers."""
    (tmp_path / "vaults").mkdir()
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_VAULTS_DIR": str(tmp_path / "vaults"),
    }
    # Makes the database.
    connect_accounts()
    with servers(tmp_path, **env) as clients:
        account = {"username": "admin", "password": _PASSWORD}
        made = clients[0].post(
            "/api/auth/register", json={**account, "token": "y" * 32}
        )
        assert made.status_code == 201, made.text
        token = clients[1].post("/api/auth/login", json=account).json()["access_token"]
        for client in clients:
            client.headers["Authorization"] = f"Bearer {token}"
        yield clients


def test_a_change_at_one_server_holds_at_the_other_at_once(
    two: list[httpx.Client],
) -> None:
    here, there = two
    for number in range(6):
        changed = here.put(
            "/api/instance-settings", json={"activity_retention_days": 100 + number}
        )
        assert changed.status_code == 200, changed.text
        shown = there.get("/api/instance-settings").json()["activity_retention_days"]
        assert shown == 100 + number
        here, there = there, here


def test_a_vault_made_at_one_server_is_there_at_the_other(
    two: list[httpx.Client],
) -> None:
    here, there = two
    assert here.post("/api/vaults", json={"name": "support"}).status_code == 201
    note = "/api/v/support/notes/a.md"
    assert there.put(note, content="from there").status_code == 200
    assert here.get(note).json()["content"].strip().endswith("from there")
    assert here.get("/api/v/support/search?q=there").json()
    assert there.delete("/api/vaults/support").status_code == 204
    assert here.get(note).status_code == 404
    # Back again before the server that removed it is asked anything.
    assert here.post("/api/vaults/support/restore").status_code == 200
    assert there.get(note).json()["content"].strip().endswith("from there")
    assert there.put(note, content="once more").status_code == 200
    assert here.get(note).json()["content"].strip().endswith("once more")
    assert here.delete("/api/vaults/support").status_code == 204
    assert there.get(note).status_code == 404


def test_many_changes_at_once_leave_both_servers_alike(
    two: list[httpx.Client],
) -> None:
    def make(number: int) -> int:
        name = {"name": f"v{number // 2}"}
        return two[number % 2].post("/api/vaults", json=name).status_code

    with ThreadPoolExecutor(8) as threads:
        made = list(threads.map(make, range(12)))
        # Each was asked for at both, and made once.
        assert sorted(made) == [201] * 6 + [409] * 6
        gone = list(
            threads.map(
                lambda n: two[n % 2].delete(f"/api/vaults/v{n // 2}").status_code,
                range(6),
            )
        )
    assert sorted(gone) == [204] * 3 + [404] * 3
    for client in two:
        names = {one["name"] for one in client.get("/api/vaults").json()}
        assert names == {"default", "v3", "v4", "v5"}


def test_a_restored_vault_is_opened_again_by_who_missed_it(
    admin: TestClient,  # noqa: F811
) -> None:
    """Removed and restored by another process between two requests here."""
    app = cast(FastAPI, admin.app)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    before = app.state.vaults["support"]
    run(
        app.state.auth_db,
        "UPDATE vaults SET removed_at = NULL, times_restored = times_restored + 1"
        " WHERE key = 'support'",
    )
    assert admin.get("/api/v/support/notes").status_code == 200
    after = app.state.vaults["support"]
    assert before.removed and after is not before
    assert current_settings().vault_ids.keys() == app.state.vaults.keys()


def test_a_server_nobody_asks_follows_too(
    admin: TestClient,  # noqa: F811
) -> None:
    app = cast(FastAPI, admin.app)
    admin.get("/api/vaults")
    run(app.state.auth_db, "UPDATE instance_settings SET activity_retention_days = 77")
    deadline = time.monotonic() + 20
    while current_settings().instance.activity_retention_days.value != 77:
        assert time.monotonic() < deadline
        time.sleep(0.1)


def test_a_vault_that_does_not_open_stops_nobody(
    admin: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = cast(FastAPI, admin.app)

    def broken(_path: Path) -> None:
        raise OSError("no such disk")

    monkeypatch.setattr(runtime_vaults, "connect", broken)
    run(
        app.state.auth_db,
        "INSERT INTO vaults (key, source, created_at)"
        " VALUES ('lost', 'runtime', now())",
    )
    listed = {one["name"]: one["status"] for one in admin.get("/api/vaults").json()}
    assert listed["lost"] == "unavailable"
    assert listed["default"] != "unavailable"


def _slow(work: Callable[..., None], seconds: float) -> Callable[..., None]:
    def slowly(*args: object, **kwargs: object) -> None:
        time.sleep(seconds)
        work(*args, **kwargs)

    return slowly


def _restored_elsewhere(app: FastAPI) -> None:
    run(
        app.state.auth_db,
        "UPDATE vaults SET times_restored = times_restored + 1, removed_at = NULL"
        " WHERE key = 'support'",
    )


def test_nobody_waits_for_the_tasks_of_a_removed_vault(
    admin: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = cast(FastAPI, admin.app)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    worker = app.state.word_worker
    monkeypatch.setattr(worker, "remove", _slow(worker.remove, 3))
    with ThreadPoolExecutor(1) as threads:
        removing = threads.submit(admin.delete, "/api/vaults/support")
        while "support" in app.state.vaults:
            time.sleep(0.01)
        began = time.monotonic()
        assert admin.get("/api/notes").status_code == 200
        assert time.monotonic() - began < 2
        assert not removing.done()
        assert removing.result().status_code == 204


def test_following_waits_for_no_scan(
    admin: TestClient,  # noqa: F811
) -> None:
    """The scans share asyncio's own threads, and can fill them for minutes."""
    app = cast(FastAPI, admin.app)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    go_on = threading.Event()

    async def fill() -> list[asyncio.Future[bool]]:
        loop = asyncio.get_running_loop()
        return [loop.run_in_executor(None, go_on.wait) for _ in range(40)]

    assert admin.portal is not None
    try:
        admin.portal.call(fill)
        run(app.state.auth_db, "UPDATE instance_settings SET token_max_days = 5")
        with ThreadPoolExecutor(1) as threads:
            asked = threads.submit(admin.get, "/api/instance-settings")
            assert asked.result(timeout=10).status_code == 200
            threads.submit(admin.delete, "/api/vaults/support")
            deadline = time.monotonic() + 10
            while "support" in app.state.vaults:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            go_on.set()
        assert current_settings().instance.token_max_days.value == 5
    finally:
        go_on.set()


def test_a_vault_is_let_go_also_when_following_fails(
    admin: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = cast(FastAPI, admin.app)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    old = app.state.vaults["support"]
    opened = []
    real = runtime_vaults.connect

    def noted(path: Path) -> IndexFile:
        opened.append(real(path))
        return opened[-1]

    def locked(*_args: object, **_kwargs: object) -> None:
        raise psycopg.errors.LockNotAvailable("too long")

    with monkeypatch.context() as patched:
        patched.setattr(runtime_vaults, "connect", noted)
        patched.setattr(runtime_vaults, "resolve_effective_settings", locked)
        _restored_elsewhere(app)
        assert admin.get("/api/notes").status_code == 503
    with pytest.raises(sqlite3.ProgrammingError):
        index_sql(opened[0], "SELECT 1")
    assert admin.get("/api/v/support/notes").status_code == 200
    assert app.state.vaults["support"] is not old
    deadline = time.monotonic() + 10
    while old.index not in app.state.retired_indexes:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_a_database_put_back_is_followed_too(
    admin: TestClient,  # noqa: F811
) -> None:
    app = cast(FastAPI, admin.app)
    for days in (5, 6, 7):
        admin.put("/api/instance-settings", json={"token_max_days": days})
    run(app.state.auth_db, "UPDATE instance_settings SET token_max_days = 3")
    run(app.state.auth_db, "UPDATE instance SET changes = 1")
    deadline = time.monotonic() + 20
    while current_settings().instance.token_max_days.value != 3:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    assert admin.get("/api/v/support/notes").status_code == 200


def test_a_change_that_was_seen_and_then_lost_is_not_waited_for(
    admin: TestClient,  # noqa: F811
) -> None:
    app = cast(FastAPI, admin.app)
    app.state.auth_db.saw(app.state.auth_db.changes_seen + 5)
    with ThreadPoolExecutor(1) as threads:
        asked = threads.submit(admin.get, "/api/notes")
        try:
            assert asked.result(timeout=10).status_code == 200
        finally:
            # Lets a request that waits for ever go.
            run(app.state.auth_db, "UPDATE instance SET changes = changes + 10")
