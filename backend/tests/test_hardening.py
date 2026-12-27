"""Defaults that keep a production install closed (0.7.1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.index.db import connect
from cerebrum.main import create_app
from cerebrum.settings import Settings, get_settings
from tests.mcp_test_support import set_test_app_env


@pytest.mark.parametrize(
    ("app_env", "cors_origins", "expected"),
    [
        ("development", None, ["http://localhost:5173"]),
        ("production", None, []),
        ("production", ["https://notes.example"], ["https://notes.example"]),
        ("development", [], []),
    ],
)
def test_cors_origins_default_to_none_in_production(
    app_env: str, cors_origins: list[str] | None, expected: list[str]
) -> None:
    settings = Settings(app_env=app_env, cors_origins=cors_origins)

    assert settings.allowed_cors_origins() == expected


def test_a_production_app_answers_no_cross_origin_preflight(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_test_app_env(vault, monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            response = client.options(
                "/api/notes",
                headers={
                    "Origin": "http://localhost:5173",
                    "Access-Control-Request-Method": "GET",
                },
            )
    finally:
        get_settings.cache_clear()

    assert "access-control-allow-origin" not in response.headers


def test_the_index_database_syncs_normally_not_fully(tmp_path: Path) -> None:
    index = connect(tmp_path / "index.sqlite3")

    with index.writing() as conn:
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    index.close()
