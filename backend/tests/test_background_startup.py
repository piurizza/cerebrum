"""Startup answers at once and every vault indexes in the background (U1,
R6, KTD9; AE5)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum import runtime_vaults
from cerebrum.index.db import connect
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import rebuild_index
from cerebrum.main import create_app
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime
from tests import test_runtime_vaults
from tests.index_support import index_sql
from tests.mcp_test_support import (
    call_tool_over_http,
    issue_test_access_token,
    set_test_app_env,
    wait_for_indexing,
)

# Holds every index build -- the startup scans included -- until released.
hold_indexing = test_runtime_vaults.hold_indexing

_NOTE = "---\ntitle: Guide\n---\nsupportword\n"


@contextmanager
def _started(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The app over `vault`, signed in as an admin, WITHOUT awaiting its
    vaults' indexing as the shared fixtures do."""
    set_test_app_env(vault, monkeypatch)
    try:
        with TestClient(create_app()) as client:
            token = issue_test_access_token(client)
            client.headers.update({"Authorization": f"Bearer {token}"})
            yield client
    finally:
        get_settings.cache_clear()


def _runtime(client: TestClient, name: str = "default") -> VaultRuntime:
    return cast(VaultRuntime, cast(FastAPI, client.app).state.vaults[name])


def _status(client: TestClient, name: str = "default") -> str:
    response = client.get("/api/vaults")
    assert response.status_code == 200, response.text
    return str({v["name"]: v for v in response.json()}[name]["status"])


def _search(client: TestClient, word: str) -> list[str]:
    response = client.get("/api/v/default/search", params={"q": word})
    assert response.status_code == 200, response.text
    return [note["path"] for note in response.json()]


def _index_ahead_of_startup(vault: Path) -> None:
    """Build the main vault's index as a previous run would have left it."""
    conn = connect(vault / ".cerebrum" / "index.sqlite3")
    try:
        rebuild_index(conn, vault)
    finally:
        conn.close()


def test_the_api_answers_while_a_new_vault_indexes(
    vault: Path, monkeypatch: pytest.MonkeyPatch, hold_indexing: threading.Event
) -> None:
    """Covers AE5."""
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")

    with _started(vault, monkeypatch) as client:
        health = client.get("/api/health")
        during = _status(client)
        watcher_during = _runtime(client).watcher_task
        hold_indexing.set()
        wait_for_indexing(client)
        after = _status(client)
        watcher = _runtime(client).watcher_task
        found = _search(client, "supportword")

        assert (health.status_code, health.json()["status"]) == (200, "ok")
        assert during == "indexing"
        assert watcher_during is None
        assert after == "ready"
        assert watcher is not None and not watcher.done()
        assert found == ["guide.md"]


def test_a_vault_whose_index_is_current_is_ready_at_once_and_rescans_behind(
    vault: Path, monkeypatch: pytest.MonkeyPatch, hold_indexing: threading.Event
) -> None:
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")
    _index_ahead_of_startup(vault)

    with _started(vault, monkeypatch) as client:
        during = _status(client)
        found = _search(client, "supportword")
        runtime = _runtime(client)
        rescanning = runtime.index_task is not None and not runtime.index_task.done()
        watcher_during = runtime.watcher_task
        hold_indexing.set()
        wait_for_indexing(client)

        assert during == "ready"
        assert found == ["guide.md"]
        assert rescanning
        assert watcher_during is None
        assert runtime.watcher_task is not None and not runtime.watcher_task.done()
        assert runtime.backstop_task is not None


def test_env_vaults_nested_on_the_host_stop_startup_before_any_scan(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (vault / "sub" / "work").mkdir(parents=True)
    work = tmp_path / "work"
    monkeypatch.setenv(
        "CEREBRUM_VAULTS", json.dumps([{"name": "work", "path": str(work)}])
    )
    scanned: list[Path] = []

    def recording(_conn: IndexFile, root: Path, *_a: Any, **_k: Any) -> None:
        scanned.append(root)

    monkeypatch.setattr(runtime_vaults, "rebuild_index", recording)
    set_test_app_env(vault, monkeypatch)
    try:
        app = create_app()
        work.symlink_to(vault / "sub" / "work", target_is_directory=True)
        with pytest.raises(ExceptionGroup) as exc_info, TestClient(app):
            pass
    finally:
        get_settings.cache_clear()

    assert exc_info.group_contains(RuntimeError, match=r"on the host")
    assert not scanned


def test_a_main_vault_whose_scan_fails_is_served_unavailable(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(runtime_vaults, "rebuild_index", boom)

    with (
        caplog.at_level(logging.ERROR, logger="cerebrum"),
        _started(vault, monkeypatch) as client,
    ):
        wait_for_indexing(client)
        health = client.get("/api/health")
        status = _status(client)
        write = client.put("/api/notes/new.md", content="x")
        runtime = _runtime(client)

    assert health.status_code == 503
    assert status == "unavailable"
    assert write.status_code == 503
    assert not (vault / "new.md").exists()
    assert (runtime.watcher_task, runtime.backstop_task) == (None, None)
    assert any(
        record.levelno == logging.ERROR
        and "'default'" in record.getMessage()
        and "could not build its index" in record.getMessage()
        for record in caplog.records
    )


def test_shutdown_during_a_startup_scan_stops_it_and_closes_the_connection(
    vault: Path, monkeypatch: pytest.MonkeyPatch, hold_indexing: threading.Event
) -> None:
    del hold_indexing
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")

    with _started(vault, monkeypatch) as client:
        runtime = _runtime(client)
        assert runtime.status == "indexing"

    assert runtime.rebuild_stop.is_set()
    assert runtime.index_task is not None and runtime.index_task.done()
    assert (runtime.watcher_task, runtime.backstop_task) == (None, None)
    with pytest.raises(sqlite3.ProgrammingError):
        index_sql(runtime.index, "SELECT 1")


def test_mcp_search_on_a_vault_still_indexing_asks_for_a_retry(
    vault: Path, monkeypatch: pytest.MonkeyPatch, hold_indexing: threading.Event
) -> None:
    monkeypatch.setattr("cerebrum.mcp.context._WAIT_FOR_INDEX_SECONDS", 0.05)
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")

    with _started(vault, monkeypatch) as client:
        token = str(client.headers["Authorization"]).removeprefix("Bearer ")
        refused = call_tool_over_http(
            client, token, "search-notes", {"query": "supportword"}
        )
        hold_indexing.set()
        wait_for_indexing(client)
        found = call_tool_over_http(
            client, token, "search-notes", {"query": "supportword"}
        )

    assert refused["isError"]
    assert refused["content"][0]["text"] == (
        "The vault 'default' is still building its index; retry in a few seconds"
    )
    assert not found.get("isError")
    assert "guide.md" in found["content"][0]["text"]


def test_a_ready_vault_whose_rescan_fails_keeps_serving_its_index(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A vault whose index was current started `ready`: a rescan that then
    fails (a transient error) keeps the index it had, writes still work,
    and the watcher and backstop start so the next rescan tries again."""
    (vault / "guide.md").write_text(_NOTE, encoding="utf-8")
    _index_ahead_of_startup(vault)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(runtime_vaults, "rebuild_index", boom)

    with (
        caplog.at_level(logging.ERROR, logger="cerebrum"),
        _started(vault, monkeypatch) as client,
    ):
        runtime = _runtime(client)
        assert runtime.index_task is not None
        deadline = time.monotonic() + 10
        while not runtime.index_task.done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runtime.index_task.done()
        health = client.get("/api/health")
        status = _status(client)
        found = _search(client, "supportword")
        write = client.put("/api/notes/new.md", content="x")

        assert health.status_code == 200
        assert status == "ready"
        assert found == ["guide.md"]
        assert write.status_code in (200, 201), write.text
        assert runtime.available
        assert runtime.watcher_task is not None
        assert runtime.backstop_task is not None
    assert any(
        "keeps serving the index it had" in record.getMessage()
        for record in caplog.records
    )
