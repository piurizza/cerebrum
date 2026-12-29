"""`GET /api/status` and `/metrics`."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum import __version__
from cerebrum.api.status import server_status
from cerebrum.auth import Caller
from cerebrum.history import recorder
from cerebrum.index.db import connect_in_memory
from cerebrum.search import embeddings
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime, access_vault
from tests import test_runtime_vaults as runtime_vaults
from tests.mcp_test_support import issue_test_access_token
from tests.postgres_support import attach_history
from tests.test_runtime_vaults import _wait_for
from tests.test_vault_routes import sign_up_member

vaults_dir = runtime_vaults.vaults_dir


def _runtime(client: TestClient) -> VaultRuntime:
    vaults = cast(FastAPI, client.app).state.vaults
    return cast(VaultRuntime, next(iter(vaults.values())))


def _status(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/status")
    assert response.status_code == 200, response.text
    told: dict[str, Any] = response.json()
    return told


@pytest.fixture(name="admin")
def _admin(client: TestClient) -> TestClient:
    client.headers["Authorization"] = f"Bearer {issue_test_access_token(client)}"
    client.put("/api/notes/a.md", content="apple")
    client.put("/api/notes/b.md", content="pear")
    return client


def test_an_admin_reads_how_the_server_is(admin: TestClient) -> None:
    told = _status(admin)
    [vault] = told.pop("vaults")
    assert told.pop("started_at")
    assert told.pop("commit") is None
    assert told == {"version": __version__, "status": "ok", "embeddings": "off"}
    del vault["watching"]
    assert vault == {
        "name": "default",
        "status": "ready",
        "reason": None,
        "notes": 2,
        "note_problems": 0,
        "meaning": None,
        "history": "off",
    }


def test_only_an_admin_reads_it(admin: TestClient) -> None:
    member = sign_up_member(admin)
    del admin.headers["Authorization"]
    assert admin.get("/api/status").status_code == 401
    assert admin.get("/api/status", headers=member).status_code == 403


def test_a_history_that_could_not_be_opened_shows(
    admin: TestClient, vault: Path, tmp_path: Path
) -> None:
    (tmp_path / "damaged").write_text("damaged" * 100)
    attach_history(vault, old_file=tmp_path / "damaged")
    try:
        told = _status(admin)
    finally:
        recorder.detach(vault)
    assert (told["status"], told["vaults"][0]["history"]) == ("degraded", "failed")


def test_it_says_how_far_search_by_meaning_is(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", "http://embedder.test")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_MODEL", "small")
    get_settings.cache_clear()
    index = _runtime(admin).index
    with index.writing() as conn:
        conn.execute(
            "INSERT INTO note_vectors SELECT path, content_hash, 'small/2',"
            " CASE path WHEN 'a.md' THEN x'00' END FROM notes"
        )
    told = _status(admin)
    assert told["vaults"][0]["meaning"] == {"embedded": 1, "failed": 1}
    with index.writing() as conn:
        conn.execute("UPDATE note_vectors SET model = 'smaller/2'")
    assert _status(admin)["vaults"][0]["meaning"] == {"embedded": 0, "failed": 0}

    monkeypatch.setattr(embeddings, "is_down", lambda: True)
    told = _status(admin)
    assert (told["status"], told["embeddings"]) == ("degraded", "down")


def test_an_index_that_cannot_be_read_shows(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = connect_in_memory()
    closed.close()
    monkeypatch.setattr(_runtime(admin), "index", closed)
    told = _status(admin)
    assert told["status"] == "degraded"
    assert told["vaults"][0]["status"] == "unavailable"
    assert "can't be read" in told["vaults"][0]["reason"]


def test_metrics_only_where_asked_for(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch, vault: Path
) -> None:
    del vault, admin.headers["Authorization"]
    assert admin.get("/metrics").status_code == 404
    monkeypatch.setenv("CEREBRUM_METRICS", "true")
    get_settings.cache_clear()
    told = admin.get("/metrics")
    assert told.headers["content-type"].startswith("text/plain")
    lines = told.text.splitlines()
    assert 'cerebrum_notes{vault="default"} 2' in lines
    assert 'cerebrum_vault_up{vault="default"} 1' in lines
    assert not [line for line in lines if "embed" in line]
    names = [line.split()[2] for line in lines if line.startswith("# TYPE")]
    assert len(names) == len(set(names))


def test_a_vault_that_is_opened_anew_is_never_taken_for_removed(
    vaults_dir: Path, admin: TestClient
) -> None:
    del vaults_dir
    assert admin.post("/api/vaults", json={"name": "alpha"}).status_code == 201
    state = cast(FastAPI, admin.app).state
    # As a request holds them that began just before.
    before = state.vaults
    old = before["alpha"]
    _wait_for(lambda: old.status == "ready")
    shutil.rmtree(old.config.root / ".cerebrum")
    _wait_for(lambda: state.vaults["alpha"] is not old)

    assert old.is_over
    assert "alpha" in {one.name for one in server_status(before).vaults}
    access_vault(state, state.auth_db, Caller("1"), "alpha", "read")
