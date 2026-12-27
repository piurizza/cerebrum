"""An extra vault that fails to start is served unavailable."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum import runtime_vaults
from cerebrum.index.index_file import IndexFile
from tests.mcp_test_support import (
    call_tool_over_http,
    issue_test_access_token,
    mcp_test_client,
)

_MAIN_A = "---\ntitle: Alpha\n---\nalphaword, see [B](b.md).\n\n- [ ] main task\n"
_WORK_PLAN = "---\ntitle: Plan\n---\nworkword, see [Alpha](a.md).\n\n- [ ] work task\n"
_FAILED_TO_START = {
    "code": "vault_unavailable",
    "detail": "This vault failed to start (its index could not be opened or "
    "built); see the server log. Nothing was written.",
}
_MCP_FAILED_TO_START = (
    "The vault 'work' failed to start (its index could not be opened or built); "
    "see the server log, nothing was written"
)


def _probe_work(client: TestClient) -> dict[str, Any]:
    """Sign in as the admin and try `work` every way a user would: list its
    notes, write over REST and over MCP, and read its runtime's tasks."""
    token = issue_test_access_token(client)
    client.headers["Authorization"] = f"Bearer {token}"
    vaults = client.get("/api/vaults")
    assert vaults.status_code == 200, vaults.text
    runtimes = client.app.state.vaults  # type: ignore[attr-defined]
    return {
        "ok": {vault["name"]: vault["ok"] for vault in vaults.json()},
        "notes": client.get("/api/v/work/notes"),
        "write": client.put("/api/v/work/notes/plan.md", content="x"),
        "mcp": call_tool_over_http(
            client,
            token,
            "update-note",
            {"path": "plan.md", "content": "x", "base_version": "*", "vault": "work"},
        ),
        "health": client.get("/api/health"),
        "main_notes": client.get("/api/notes"),
        "tasks": (runtimes["work"].watcher_task, runtimes["work"].backstop_task),
        "main_tasks": (
            runtimes["default"].watcher_task,
            runtimes["default"].backstop_task,
        ),
    }


def _assert_work_unavailable(probe: dict[str, Any], work: Path) -> None:
    assert probe["ok"] == {"default": True, "work": False}
    assert (probe["notes"].status_code, probe["notes"].json()) == (200, [])
    assert (probe["write"].status_code, probe["write"].json()) == (
        503,
        _FAILED_TO_START,
    )
    assert probe["mcp"]["isError"], probe["mcp"]
    assert probe["mcp"]["content"][0]["text"] == _MCP_FAILED_TO_START
    assert (work / "plan.md").read_text(encoding="utf-8") == _WORK_PLAN
    assert (probe["health"].status_code, probe["health"].json()["status"]) == (
        200,
        "degraded",
    )
    assert probe["tasks"] == (None, None)
    # The main vault still watches, so the missing tasks are `work`'s own.
    assert all(task is not None for task in probe["main_tasks"])


def _logged_error_for_work(caplog: pytest.LogCaptureFixture, word: str) -> bool:
    return any(
        record.levelno == logging.ERROR
        and "'work'" in record.getMessage()
        and word in record.getMessage()
        for record in caplog.records
    )


def test_an_extra_vault_whose_index_cannot_open_is_served_unavailable(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One extra vault failing to start must not take the server, and the
    other vaults, down with it: it is served empty, `ok: false`, with
    writes refused and no watcher, and the log says which vault."""
    if os.geteuid() == 0:
        pytest.skip("root writes through folder permissions")
    work = tmp_path / "work"
    work.mkdir()
    (work / "plan.md").write_text(_WORK_PLAN, encoding="utf-8")
    (vault / "a.md").write_text(_MAIN_A, encoding="utf-8")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    monkeypatch.setenv(
        "CEREBRUM_VAULTS",
        json.dumps(
            [{"name": "work", "path": str(work), "index_path": str(locked / "w.db")}]
        ),
    )
    try:
        with (
            caplog.at_level(logging.ERROR, logger="cerebrum"),
            mcp_test_client(vault, monkeypatch) as client,
        ):
            probe = _probe_work(client)
    finally:
        locked.chmod(0o700)

    _assert_work_unavailable(probe, work)
    assert {item["path"] for item in probe["main_notes"].json()} == {"a.md"}
    assert _logged_error_for_work(caplog, "")


def test_a_failed_index_build_makes_an_extra_vault_unavailable(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The main vault's failed build is `test_background_startup.py`'s."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "plan.md").write_text(_WORK_PLAN, encoding="utf-8")
    monkeypatch.setenv(
        "CEREBRUM_VAULTS", json.dumps([{"name": "work", "path": str(work)}])
    )
    work_root = work.resolve()
    real_rebuild = runtime_vaults.rebuild_index

    def rebuild(conn: IndexFile, root: Path, *args: Any, **kw: Any) -> None:
        if root.resolve() == work_root:
            raise sqlite3.DatabaseError("database disk image is malformed")
        real_rebuild(conn, root, *args, **kw)

    monkeypatch.setattr(runtime_vaults, "rebuild_index", rebuild)

    with (
        caplog.at_level(logging.ERROR, logger="cerebrum"),
        mcp_test_client(vault, monkeypatch) as client,
    ):
        probe = _probe_work(client)

    _assert_work_unavailable(probe, work)
    assert _logged_error_for_work(caplog, "build")
