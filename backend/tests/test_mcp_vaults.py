"""The MCP tools on a server with several vaults (R13): the `vault`
argument, the access rule (`vault_role`) and list-vaults. Calls go through
the in-memory client; `test_vault_routes.py` covers them over HTTP."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.client import CallToolResult

from cerebrum.settings import get_settings
from tests.mcp_test_support import add_accounts, extra_vaults_env, multi_vault_mcp
from tests.test_mcp_tools import _call, _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


@dataclass
class _Vaults:
    mcp: FastMCP
    dirs: dict[str, Path]
    admin_id: str
    member_id: str
    sign_in_as: Callable[[str | None], None]


@pytest.fixture
def vaults(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    mcp_caller: Callable[[str | None], None],
) -> Iterator[_Vaults]:
    """The three vaults of `extra_vaults_env`, each holding an `a.md` of
    its own, with calls made as an admin unless a test signs in as the
    member."""
    dirs = extra_vaults_env(vault, monkeypatch)
    for name, root in dirs.items():
        _write_note(root, "a.md", f"---\ntitle: {name} A\n---\n{name} body\n")
    admin_id, member_id = add_accounts(auth_db)
    mcp_caller(admin_id)
    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            yield _Vaults(mcp, dirs, admin_id, member_id, mcp_caller)
    finally:
        get_settings.cache_clear()


def _error(result: CallToolResult) -> str:
    assert result.is_error
    return str(result.content[0].text)


def test_create_note_in_a_read_only_vault_fails_and_without_vault_writes_main(
    vaults: _Vaults,
) -> None:
    """AE3."""
    args = {"path": "new.md", "content": "hello"}

    refused = _call(
        vaults.mcp, "create-note", {**args, "vault": "archive"}, raise_on_error=False
    )
    created = _call(vaults.mcp, "create-note", args)

    assert "read-only" in _error(refused)
    assert not (vaults.dirs["archive"] / "new.md").exists()
    assert created.data.content.endswith("hello\n")
    assert (vaults.dirs["default"] / "new.md").exists()
    assert not (vaults.dirs["work"] / "new.md").exists()


def test_a_member_naming_another_vault_gets_the_unknown_vault_error(
    vaults: _Vaults,
) -> None:
    vaults.sign_in_as(vaults.member_id)

    work = _call(
        vaults.mcp, "get-note", {"path": "a.md", "vault": "work"}, raise_on_error=False
    )
    unknown = _call(
        vaults.mcp, "get-note", {"path": "a.md", "vault": "nope"}, raise_on_error=False
    )
    own = _call(vaults.mcp, "get-note", {"path": "a.md"})

    assert _error(work).replace("work", "X") == _error(unknown).replace("nope", "X")
    assert "No vault named" in _error(work)
    assert "default body" in own.data.content


def test_list_vaults_gives_a_member_the_main_vault_and_an_admin_every_vault(
    vaults: _Vaults,
) -> None:
    def listed() -> list[tuple[object, ...]]:
        result = _call(vaults.mcp, "list-vaults", {})
        assert result.structured_content is not None
        return [
            (
                v["name"],
                v["is_default"],
                v["read_only"],
                v["role"],
                v["link_format"],
                v["ok"],
            )
            for v in result.structured_content["result"]
        ]

    admin_view = listed()
    vaults.sign_in_as(vaults.member_id)
    member_view = listed()

    assert admin_view == [
        ("default", True, False, "write", "markdown", True),
        ("work", False, False, "write", "markdown", True),
        ("archive", False, True, "read", "markdown", True),
    ]
    assert member_view == [("default", True, False, "write", "markdown", True)]


def test_read_tools_read_the_vault_they_name(vaults: _Vaults) -> None:
    for name in ("default", "work", "archive"):
        note = _call(vaults.mcp, "get-note", {"path": "a.md", "vault": name})
        listed = _call(vaults.mcp, "list-notes", {"vault": name})
        found = _call(vaults.mcp, "search-notes", {"query": "body", "vault": name})
        graph = _call(vaults.mcp, "get-graph", {"vault": name})

        assert note.data.title == f"{name} A"
        assert [item.title for item in listed.data] == [f"{name} A"]
        assert [item.title for item in found.data] == [f"{name} A"]
        assert [node.title for node in graph.data.nodes] == [f"{name} A"]
        assert _call(vaults.mcp, "get-backlinks", {"path": "a.md", "vault": name})


def test_a_call_without_a_signed_in_account_is_refused(vaults: _Vaults) -> None:
    vaults.sign_in_as(None)

    result = _call(vaults.mcp, "list-notes", {}, raise_on_error=False)

    assert _error(result) == "Not authenticated"


def test_vaults_with_different_link_formats_point_to_list_vaults(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CEREBRUM_LINK_FORMAT", "wikilink")
    extra_vaults_env(vault, monkeypatch)
    work = json.loads(os.environ["CEREBRUM_VAULTS"])[0]
    monkeypatch.setenv(
        "CEREBRUM_VAULTS", json.dumps([{**work, "link_format": "markdown"}])
    )
    get_settings.cache_clear()

    async def run() -> None:
        async with Client(mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            for name in ("create-note", "update-note", "append-to-note", "edit-note"):
                description = tools[name].description or ""
                assert "list-vaults gives each vault's link_format" in description

    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            asyncio.run(run())
    finally:
        get_settings.cache_clear()


def test_a_single_vault_offers_no_list_vaults(db: sqlite3.Connection) -> None:
    """With one vault there is nothing to choose between, so the tool
    list stays what a single-vault install has always offered."""

    async def run() -> None:
        async with Client(_mcp_server(db)) as client:
            names = sorted(tool.name for tool in await client.list_tools())
            assert "list-vaults" not in names
            assert "create-note" in names

    asyncio.run(run())


@pytest.mark.usefixtures("read_only_env")
def test_a_multi_vault_server_with_only_read_only_vaults_offers_no_writes(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extra_vaults_env(vault, monkeypatch, names=("archive",))

    async def run() -> None:
        async with Client(mcp) as client:
            names = sorted(tool.name for tool in await client.list_tools())
            assert "list-vaults" in names
            assert "create-note" not in names
            assert "add-task" not in names

    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            asyncio.run(run())
    finally:
        get_settings.cache_clear()
