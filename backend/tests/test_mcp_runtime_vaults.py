"""The MCP tools on a server whose vaults change while it runs (U11, R16,
KTD14): a vault created after startup, and one still building its first
index. Calls go over HTTP as real accounts, against the app's own registry;
`test_mcp_vaults.py` covers the tool list on a fixed one."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.mcp import context
from tests import test_runtime_vaults as runtime_vaults
from tests.mcp_test_support import call_tool_over_http
from tests.test_runtime_vaults import _create, _wait_status
from tests.test_runtime_vaults import _write_note as _write_vault_note
from tests.test_vault_routes import sign_up_member

# The fixtures of vaults created in the running app (U10), reused here.
vaults_dir = runtime_vaults.vaults_dir
admin = runtime_vaults.admin
hold_indexing = runtime_vaults.hold_indexing


def _over_http(admin_client: TestClient, tool: str, **arguments: object) -> str:
    """The text of `tool`'s answer to an admin's MCP call, an error or not."""
    token = str(admin_client.headers["Authorization"]).removeprefix("Bearer ")
    return _answer(call_tool_over_http(admin_client, token, tool, arguments))


def _answer(result: dict[str, object]) -> str:
    content = result["content"]
    assert isinstance(content, list)
    return str(content[0]["text"]) + ("" if not result.get("isError") else " [error]")


def test_a_vault_created_after_startup_is_listed_and_accepts_notes(
    admin: TestClient,
) -> None:
    _create(admin, "alpha")
    _wait_status(admin, "alpha", "ready")

    listed = json.loads(_over_http(admin, "list-vaults"))
    created = _over_http(admin, "create-note", vault="alpha", path="n.md", content="hi")

    assert "alpha" in {vault["name"] for vault in listed}
    assert "[error]" not in created
    assert (admin.app.state.vaults["alpha"].config.root / "n.md").exists()


def test_an_indexing_vault_asks_for_a_retry_but_reads_and_writes_work(
    admin: TestClient,
    vaults_dir: Path,
    hold_indexing: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cerebrum.mcp.context._WAIT_FOR_INDEX_SECONDS", 0.05)
    _write_vault_note(vaults_dir / "alpha", "guide.md")
    _create(admin, "alpha")
    retry = (
        "The vault 'alpha' is still building its index; retry in a few seconds [error]"
    )

    refused = {
        tool: _over_http(admin, tool, vault="alpha")
        for tool in ("search-notes", "list-notes", "get-graph", "list-tasks")
    }
    backlinks = _over_http(admin, "get-backlinks", vault="alpha", path="guide.md")
    read = _over_http(admin, "get-note", vault="alpha", path="guide.md")
    written = _over_http(admin, "create-note", vault="alpha", path="n.md", content="x")
    hold_indexing.set()
    _wait_status(admin, "alpha", "ready")
    found = _over_http(admin, "search-notes", vault="alpha", query="supportword")

    assert set(refused.values()) == {retry}
    assert backlinks == retry
    assert "supportword" in read
    assert "[error]" not in written
    assert "guide.md" in found
    assert "[error]" not in found


def test_a_first_call_waits_for_the_index_of_a_new_vault(
    admin: TestClient, vaults_dir: Path, hold_indexing: threading.Event
) -> None:
    _write_vault_note(vaults_dir / "alpha", "guide.md")
    _create(admin, "alpha")

    built = threading.Timer(0.3, hold_indexing.set)
    built.start()
    found = _over_http(admin, "search-notes", vault="alpha", query="supportword")
    built.join()

    assert "guide.md" in found
    assert "[error]" not in found


def test_what_a_waiting_call_does_not_answer_from(
    admin: TestClient, hold_indexing: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    del hold_indexing
    _create(admin, "alpha")
    runtime = admin.app.state.vaults["alpha"]  # type: ignore[attr-defined]
    soon = context._is_indexed_soon  # pylint: disable=protected-access

    # Too many wait already.
    with monkeypatch.context() as full:
        full.setattr(context, "_waiting", threading.BoundedSemaphore(1))
        with context._waiting:  # pylint: disable=protected-access
            assert not soon(runtime)

    # Opened anew meanwhile, which ends the build as it is.
    runtime.replaced = True
    runtime.indexing = False
    assert not soon(runtime)


def test_a_caller_without_access_to_an_indexing_vault_gets_the_unknown_vault_error(
    admin: TestClient, hold_indexing: threading.Event
) -> None:
    del hold_indexing
    member = sign_up_member(admin)
    _create(admin, "alpha")
    token = member["Authorization"].removeprefix("Bearer ")

    answer = _answer(
        call_tool_over_http(admin, token, "search-notes", {"vault": "alpha"})
    )

    assert answer == (
        "No vault named 'alpha'; call list-vaults to see the vaults you can use [error]"
    )
