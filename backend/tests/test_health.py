from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.mcp_test_support import mcp_test_client


def test_health_ok(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_degraded_when_vault_missing(client: TestClient, vault: Path) -> None:
    shutil.rmtree(vault)

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json()["status"] == "degraded"


def _client_with_extra_vaults(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, create: bool
) -> Iterator[TestClient]:
    work = tmp_path / "work"
    archive = tmp_path / "archive"
    if create:
        work.mkdir()
        archive.mkdir()
    monkeypatch.setenv(
        "CEREBRUM_VAULTS",
        json.dumps(
            [
                {"name": "work", "path": str(work)},
                {
                    "name": "archive",
                    "path": str(archive),
                    "read_only": True,
                    "index_path": str(tmp_path / "state" / "archive.sqlite3"),
                },
            ]
        ),
    )
    return mcp_test_client(vault, monkeypatch)


def test_health_ok_when_every_vault_folder_exists(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _client_with_extra_vaults(vault, tmp_path, monkeypatch, create=True) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_degraded_but_200_when_only_an_extra_vault_is_missing(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 200, not 503: compose starts the frontend only once the backend is
    # healthy, and the desktop app refuses a non-2xx answer, so one missing
    # extra vault must not take every vault offline.
    with _client_with_extra_vaults(
        vault, tmp_path, monkeypatch, create=False
    ) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert set(response.json()) == {"status", "app_name"}
    assert response.json()["status"] == "degraded"
    assert "archive" not in response.text
    assert "work" not in response.text


def test_health_is_503_when_the_main_vault_is_missing_whatever_the_extras(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _client_with_extra_vaults(vault, tmp_path, monkeypatch, create=True) as client:
        shutil.rmtree(vault)
        response = client.get("/api/health")

    assert response.status_code == 503
    assert set(response.json()) == {"status", "app_name"}
    assert response.json()["status"] == "degraded"
