"""`/api/mcp/?tools=memory`: the few tools that a memory agent needs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastmcp.tools import Tool
from mcp.types import INVALID_PARAMS

from cerebrum.mcp.proposal_tools import PROPOSAL_TOOLS
from cerebrum.mcp.tool_sets import ToolSets
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    issue_test_access_token,
    mcp_test_client,
)

_MEMORY = ["append-to-note", "create-note", "edit-note", "get-note", "search-notes"]
# About 600 tokens. Raise it on purpose, with a reason.
_MEMORY_BUDGET_CHARS = 2_300

Ask = Callable[..., dict[str, Any]]


@contextmanager
def _asking(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Ask]:
    """Sends one request in a session of its own at an address."""
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)

        def send(query: str, method: str, **params: object) -> dict[str, Any]:
            address = f"/api/mcp/{query}"
            headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
            begun = client.post(address, json=INITIALIZE_PAYLOAD, headers=headers)
            headers["mcp-session-id"] = begun.headers["mcp-session-id"]
            request = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}
            answer = client.post(address, json=request, headers=headers).text
            said: dict[str, Any] = json.loads(answer.split("data: ", 1)[1])
            return said

        yield send


@pytest.fixture
def ask(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Ask]:
    with _asking(vault, monkeypatch) as send:
        yield send


def _tools(answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in answer["result"]["tools"]}


def test_a_memory_agent_gets_few_tools_in_few_words(ask: Ask) -> None:
    tools = _tools(ask("?tools=memory", "tools/list"))
    assert sorted(tools) == _MEMORY
    seen = [
        [tool["name"], tool["description"], tool["inputSchema"]]
        for tool in tools.values()
    ]
    assert len(json.dumps(seen)) < _MEMORY_BUDGET_CHARS
    every = _tools(ask("", "tools/list"))
    # None of them points to a tool that is not there.
    for tool in tools.values():
        for name in every.keys() - tools.keys():
            assert name not in tool["description"]


def test_the_set_is_about_tokens_and_not_about_access(ask: Ask) -> None:
    made = ask(
        "?tools=memory",
        "tools/call",
        name="create-note",
        arguments={"path": "a.md", "content": "# A\n"},
    )
    assert made["result"]["content"][0]["text"].startswith("Saved 'a.md'")
    listed = ask("?tools=memory", "tools/call", name="list-notes", arguments={})
    assert not listed["result"].get("isError")


def test_an_unknown_set_is_refused(ask: Ask) -> None:
    error = ask("?tools=memories", "tools/list")["error"]
    assert "There is no tool set 'memories': use tools=memory" in error["message"]
    assert error["code"] == INVALID_PARAMS


def test_a_newer_client_is_told_about_an_unknown_set_too(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newer = "2026-07-28"
    with mcp_test_client(vault, monkeypatch) as client:
        headers = {
            **MCP_HEADERS,
            "Authorization": f"Bearer {issue_test_access_token(client)}",
            "MCP-Protocol-Version": newer,
            "Mcp-Method": "tools/list",
        }
        prefix = "io.modelcontextprotocol"
        meta = {
            f"{prefix}/protocolVersion": newer,
            f"{prefix}/clientInfo": {"name": "test", "version": "1"},
            f"{prefix}/clientCapabilities": {},
        }
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {"_meta": meta},
        }
        refused = client.post("/api/mcp/?tools=memories", json=request, headers=headers)
        assert "There is no tool set 'memories'" in refused.text
        listed = client.post("/api/mcp/?tools=memory", json=request, headers=headers)
        assert "append-to-note" in listed.text
        assert "delete-note" not in listed.text


def _listed_with(
    names: set[str], by_meaning: bool, monkeypatch: pytest.MonkeyPatch, links: str = ""
) -> dict[str, Tool]:
    """What the memory set makes of a server's tools with these names."""
    monkeypatch.setattr("cerebrum.mcp.tool_sets._asked_for", lambda: "memory")
    tools = [
        Tool(
            name=name,
            description=f"Long. {links}",
            parameters={"properties": {"path": {}, "vault": {}, "mode": {}}},
        )
        for name in sorted(names)
    ]

    async def every(_context: object) -> list[Tool]:
        return tools

    listed = asyncio.run(ToolSets(by_meaning).on_list_tools(MagicMock(), every))
    # The server's own tools are shared by every session.
    assert all("mode" in tool.parameters["properties"] for tool in tools)
    return {tool.name: tool for tool in listed}


def test_the_vaults_and_the_proposals_stay_where_there_are_any(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    more = {"list-vaults", *PROPOSAL_TOOLS}
    listed = _listed_with({*_MEMORY, *more, "move-note"}, False, monkeypatch)
    assert set(listed) == {*_MEMORY, *more}
    assert listed["get-note"].parameters["properties"].keys() == {"path", "vault"}


@pytest.mark.parametrize("by_meaning", [True, False])
def test_search_by_meaning_warns_that_it_always_finds_something(
    by_meaning: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = _listed_with({"search-notes"}, by_meaning, monkeypatch)
    said = listed["search-notes"].description or ""
    assert ("even when none is about the topic" in said) is by_meaning


def test_a_memory_agent_is_told_how_the_vault_links(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_LINK_FORMAT", "wikilink")
    with _asking(vault, monkeypatch) as ask:
        said = _tools(ask("?tools=memory", "tools/list"))["create-note"]["description"]
    assert "Link notes with wikilinks by file name" in said


def test_with_one_vault_no_tool_asks_for_one_but_all_take_it(ask: Ask) -> None:
    tools = _tools(ask("", "tools/list"))
    assert len(tools) > len(_MEMORY)
    for tool in tools.values():
        assert "vault" not in tool["inputSchema"]["properties"]
    named = ask("", "tools/call", name="list-notes", arguments={"vault": "default"})
    assert not named["result"].get("isError")
