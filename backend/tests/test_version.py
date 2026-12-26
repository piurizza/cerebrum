"""The running version, over REST and MCP."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum import __version__
from cerebrum.mcp.server import create_mcp_server

_ROOT = Path(__file__).parents[2]


def test_the_version_is_the_released_one() -> None:
    """Fails when the release tool stops bumping one of the two, say because
    the marker comment was lost."""
    manifest = json.loads(
        (_ROOT / ".release-please-manifest.json").read_text(encoding="utf-8")
    )
    assert __version__ == manifest["."]


def test_the_release_tool_is_told_to_bump_it() -> None:
    config = json.loads(
        (_ROOT / "release-please-config.json").read_text(encoding="utf-8")
    )
    path = "backend/src/cerebrum/__init__.py"
    assert {"type": "generic", "path": path} in config["packages"]["."]["extra-files"]
    [line] = [
        line
        for line in (_ROOT / path).read_text(encoding="utf-8").splitlines()
        if line.startswith("__version__ =")
    ]
    assert line.endswith("# x-release-please-version")


@pytest.mark.parametrize(("commit", "shown"), [("abc123", "abc123"), ("", None)])
def test_a_signed_in_caller_reads_version_and_commit(
    authenticated_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    commit: str,
    shown: str | None,
) -> None:
    monkeypatch.setenv("CEREBRUM_BUILD_COMMIT", commit)

    response = authenticated_client.get("/api/version")

    assert response.json() == {"version": __version__, "commit": shown}


def test_mcp_reports_cerebrums_version_not_the_librarys(client: TestClient) -> None:
    app = client.app
    assert isinstance(app, FastAPI)

    async def server_version() -> str:
        async with Client(create_mcp_server(app)) as mcp:
            info = mcp.server_info
            assert info is not None
            return info.version

    assert asyncio.run(server_version()) == __version__


def test_a_signed_in_caller_reads_the_api_description(
    authenticated_client: TestClient,
) -> None:
    answer = authenticated_client.get("/api/openapi.json")
    assert answer.status_code == 200
    assert "/api/version" in answer.json()["paths"]
    assert answer.json()["info"]["version"] == __version__
    nobody = authenticated_client.get(
        "/api/openapi.json", headers={"Authorization": ""}
    )
    assert nobody.status_code == 401
