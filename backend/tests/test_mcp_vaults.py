"""The MCP tools on a server with several vaults (R13): the `vault`
argument, the access rule (`vault_role`) and list-vaults. Calls go through
the in-memory client; `test_vault_routes.py` covers them over HTTP."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.client import CallToolResult

from cerebrum.auth_db import AccountsStore
from cerebrum.read_only import VaultFolderMissingError
from cerebrum.settings import get_settings
from tests.mcp_test_support import (
    add_accounts,
    extra_vaults_env,
    multi_vault_mcp,
)
from tests.test_mcp_tools import _call, _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


@dataclass
class _Vaults:
    mcp: FastMCP
    dirs: dict[str, Path]
    admin_id: str
    member_id: str
    sign_in_as: Callable[..., None]


@pytest.fixture(autouse=True)
def _forget_settings() -> Iterator[None]:
    """Leave no other test the settings of these: after `monkeypatch` is undone."""
    yield
    get_settings.cache_clear()


@pytest.fixture
def vaults(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: AccountsStore,
    monkeypatch: pytest.MonkeyPatch,
    mcp_caller: Callable[..., None],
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
    assert created.content[0].text.startswith("Saved 'new.md' (version ")
    assert (vaults.dirs["default"] / "new.md").read_text().endswith("hello\n")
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
    assert "default body" in own.content[0].text


def test_a_read_only_token_reads_every_vault_its_account_can_but_writes_none(
    vaults: _Vaults,
) -> None:
    """R8: the account's vaults, each capped at read. A vault the account
    cannot use still gives the unknown-vault error, so the read-only
    refusal confirms no vault name."""
    vaults.sign_in_as(vaults.admin_id, read_only=True)

    for name in ("default", "work", "archive"):
        note = _call(vaults.mcp, "get-note", {"path": "a.md", "vault": name})
        assert f"{name} body" in note.content[0].text
        refused = _call(
            vaults.mcp,
            "create-note",
            {"path": "new.md", "content": "x", "vault": name},
            raise_on_error=False,
        )
        assert _error(refused) == (
            "This token is read-only: it can only read notes; nothing was written"
        )
        assert not (vaults.dirs[name] / "new.md").exists()
    listed = _call(vaults.mcp, "list-vaults", {})
    assert {(v["name"], v["role"]) for v in listed.structured_content["result"]} == {
        ("default", "read"),
        ("work", "read"),
        ("archive", "read"),
    }

    vaults.sign_in_as(vaults.member_id, read_only=True)
    hidden = _call(
        vaults.mcp,
        "create-note",
        {"path": "new.md", "content": "x", "vault": "work"},
        raise_on_error=False,
    )
    assert "No vault named 'work'" in _error(hidden)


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
        ("default", True, False, "owner", "markdown", True),
        ("work", False, False, "owner", "markdown", True),
        ("archive", False, True, "read", "markdown", True),
    ]
    assert member_view == [("default", True, False, "write", "markdown", True)]


def test_read_tools_read_the_vault_they_name(vaults: _Vaults) -> None:
    for name in ("default", "work", "archive"):
        note = _call(vaults.mcp, "get-note", {"path": "a.md", "vault": name})
        listed = _call(vaults.mcp, "list-notes", {"vault": name})
        found = _call(vaults.mcp, "search-notes", {"query": "body", "vault": name})
        graph = _call(vaults.mcp, "get-graph", {"vault": name})

        assert f"title: {name} A" in note.content[0].text
        assert [item["title"] for item in listed.data["notes"]] == [f"{name} A"]
        assert [item["title"] for item in found.data] == [f"{name} A"]
        assert [node.title for node in graph.data.nodes] == [f"{name} A"]
        assert _call(vaults.mcp, "get-backlinks", {"path": "a.md", "vault": name})


def test_the_tool_list_stays_small_with_several_vaults(vaults: _Vaults) -> None:
    async def size() -> int:
        async with Client(vaults.mcp) as client:
            tools = await client.list_tools()
            return sum(len(tool.model_dump_json(exclude_none=True)) for tool in tools)

    # list-vaults and what points to it, on top of the one-vault budget in
    # test_mcp_size.py. Raised from 18,000 when search-notes got quotes.
    assert asyncio.run(size()) < 19_000


def test_a_call_without_a_signed_in_account_is_refused(vaults: _Vaults) -> None:
    vaults.sign_in_as(None)

    result = _call(vaults.mcp, "list-notes", {}, raise_on_error=False)

    assert _error(result) == "Not authenticated"


def test_vaults_with_different_link_formats_point_to_list_vaults(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: AccountsStore,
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
                assert "link_format in list-vaults" in description

    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            asyncio.run(run())
    finally:
        get_settings.cache_clear()


def test_vaults_that_agree_on_a_link_format_still_point_to_list_vaults(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: AccountsStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The format can change in the app after the tools are registered, so
    the description never names it, even while every vault shares one."""
    monkeypatch.setenv("CEREBRUM_LINK_FORMAT", "wikilink")
    extra_vaults_env(vault, monkeypatch)
    get_settings.cache_clear()

    async def run() -> None:
        async with Client(mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            for name in ("create-note", "update-note", "append-to-note", "edit-note"):
                description = tools[name].description or ""
                assert "link_format in list-vaults" in description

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
    auth_db: AccountsStore,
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


# The `vault` argument and the unknown-vault error say what this server
# offers: list-vaults only exists with more than one vault.

_SEVERAL_VAULTS_ARG = "Vault name from list-vaults; omit for the main vault."


def _vault_argument_descriptions(mcp: FastMCP) -> set[str]:
    async def run() -> set[str]:
        async with Client(mcp) as client:
            tools = await client.list_tools()
        with_vault = [t for t in tools if "vault" in t.input_schema["properties"]]
        assert len(with_vault) > 5
        return {
            t.input_schema["properties"]["vault"]["description"] for t in with_vault
        }

    return asyncio.run(run())


def test_the_vault_argument_points_to_list_vaults_with_several_vaults(
    vaults: _Vaults,
) -> None:
    unknown = _call(vaults.mcp, "list-notes", {"vault": "nope"}, raise_on_error=False)

    assert _vault_argument_descriptions(vaults.mcp) == {_SEVERAL_VAULTS_ARG}
    assert _error(unknown) == (
        "No vault named 'nope'; call list-vaults to see the vaults you can use"
    )


def test_a_single_vault_says_to_leave_a_wrong_one_out(
    db: sqlite3.Connection,
) -> None:
    mcp = _mcp_server(db)

    unknown = _call(mcp, "list-notes", {"vault": "nope"}, raise_on_error=False)

    assert _error(unknown) == (
        "No vault named 'nope'; this server has one vault, so leave `vault` out"
    )


def test_leaving_vault_out_when_the_main_vault_is_refused_says_so(
    vaults: _Vaults, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An account with no access to the main vault, with several vaults
    served, is told to pass `vault`, not given a vault name it never typed."""
    monkeypatch.setattr("cerebrum.vaults.vault_role", lambda *args: None)

    result = _call(vaults.mcp, "list-notes", {}, raise_on_error=False)

    assert _error(result) == (
        "You can't use the main vault; pass `vault` "
        "(call list-vaults to see the vaults you can use)"
    )


def test_a_single_vault_server_says_the_account_has_no_access(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one vault, "leave `vault` out" would loop: the agent already did."""
    monkeypatch.setattr("cerebrum.vaults.vault_role", lambda *args: None)
    mcp = _mcp_server(db)

    result = _call(mcp, "list-notes", {}, raise_on_error=False)

    assert _error(result) == (
        "This account has no access to this server's vault; "
        "ask an admin to give it a rule"
    )


# A folder that disappears after `resolve_vault` checked it: the write
# net's refusal (`read_only.py`) reaches the agent as the same error.

_MCP_WRITES: dict[str, dict[str, object]] = {
    "create-note": {"path": "b.md", "content": "x"},
    "update-note": {"path": "a.md", "content": "x", "base_version": "*"},
    "append-to-note": {"path": "a.md", "content": "x"},
    "edit-note": {"path": "a.md", "old_text": "body", "new_text": "x"},
    "delete-note": {"path": "a.md"},
    "move-note": {"path": "a.md", "new_path": "b.md"},
    "add-task": {"text": "New", "date": "2026-10-26"},
    "set-task-done": {
        "path": "a.md",
        "line": 4,
        "text": "t",
        "done": True,
        "date": "2026-10-26",
    },
}


@pytest.mark.parametrize(("tool", "arguments"), _MCP_WRITES.items(), ids=_MCP_WRITES)
def test_a_folder_vanishing_during_a_write_gives_the_missing_folder_error(
    vaults: _Vaults,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise VaultFolderMissingError

    for service in (
        "cerebrum.mcp.notes_tools.write_note",
        "cerebrum.mcp.notes_tools.modify_note",
        "cerebrum.mcp.notes_tools.discard_note",
        "cerebrum.mcp.notes_tools.move_note",
        "cerebrum.mcp.task_tools.add_task",
        "cerebrum.mcp.task_tools.set_task_done",
    ):
        monkeypatch.setattr(service, refuse)

    result = _call(
        vaults.mcp, tool, {**arguments, "vault": "work"}, raise_on_error=False
    )

    assert _error(result) == (
        "The vault 'work' has no folder right now; nothing was written"
    )


def test_a_write_to_the_main_vault_recreates_its_missing_folder(
    vaults: _Vaults,
) -> None:
    main = vaults.dirs["default"]
    shutil.rmtree(main)

    created = _call(vaults.mcp, "create-note", {"path": "new.md", "content": "hi"})

    assert created.content[0].text.startswith("Saved 'new.md' (version ")
    assert (main / "new.md").read_text().endswith("hi\n")
    assert (main / "new.md").exists()


# A base folder (`CEREBRUM_VAULTS_DIR`): vaults can appear while the server
# runs, so the tools are offered for the vaults there may be (KTD14).
# `test_mcp_runtime_vaults.py` covers vaults created in a running app.

# The tools of a single-vault install (no `list-vaults`).
_SINGLE_VAULT_TOOLS = sorted(
    [f"{verb}-note" for verb in ("create", "update", "edit", "delete", "move", "get")]
    + ["append-to-note", "list-notes", "search-notes", "get-graph", "get-backlinks"]
    + ["list-tasks", "add-task", "set-task-done"]
)


def _tool_names(mcp: FastMCP) -> list[str]:
    async def run() -> list[str]:
        async with Client(mcp) as client:
            return sorted(tool.name for tool in await client.list_tools())

    return asyncio.run(run())


def test_without_a_base_folder_a_single_vault_offers_exactly_the_v060_tools(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CEREBRUM_VAULTS_DIR", raising=False)
    get_settings.cache_clear()

    assert _tool_names(_mcp_server(db)) == _SINGLE_VAULT_TOOLS


def test_a_single_vault_with_a_base_folder_offers_list_vaults_and_the_writes(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(tmp_path))
    get_settings.cache_clear()
    mcp = _mcp_server(db)

    unknown = _call(mcp, "list-notes", {"vault": "nope"}, raise_on_error=False)
    listed = _call(mcp, "list-vaults", {})

    assert _tool_names(mcp) == sorted([*_SINGLE_VAULT_TOOLS, "list-vaults"])
    assert _vault_argument_descriptions(mcp) == {_SEVERAL_VAULTS_ARG}
    assert _error(unknown) == (
        "No vault named 'nope'; call list-vaults to see the vaults you can use"
    )
    assert [item["name"] for item in listed.structured_content["result"]] == ["default"]
