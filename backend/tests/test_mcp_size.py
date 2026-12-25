"""What an agent pays for through MCP: the tool list and search hits."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from fastmcp import Client

from cerebrum.index.indexer import upsert_note
from tests.test_mcp_tools import _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


def test_search_hits_leave_out_what_is_empty_and_the_created_date(
    vault: Path, db: sqlite3.Connection
) -> None:
    _write_note(vault, "plain.md", "---\ntitle: Plain\n---\nkeyword")
    _write_note(
        vault,
        "full.md",
        "---\ntitle: Full\ntags: [work]\ndescription: About it\n"
        "created: 2026-12-01T10:00:00\nupdated: 2026-12-02T10:00:00\n---\nkeyword",
    )
    upsert_note(db, vault, "plain.md")
    upsert_note(db, vault, "full.md")
    mcp = _mcp_server(db)

    async def run() -> None:
        async with Client(mcp) as client:
            result = await client.call_tool("search-notes", {"query": "keyword"})
            hits = {hit["path"]: hit for hit in result.data}
            for hit in hits.values():
                assert hit.pop("match") == "all"
                # Two digits: more would cost tokens and say nothing.
                assert len(f"{hit.pop('score'):e}".split("e")[0].rstrip("0")) <= 3
            assert hits["plain.md"] == {"path": "plain.md", "title": "Plain"}
            assert hits["full.md"] == {
                "path": "full.md",
                "title": "Full",
                "tags": ["work"],
                "updated": "2026-12-02",
                "description": "About it",
            }

    asyncio.run(run())


# About 4,000 tokens for the whole tool list (it was 4,700 before the
# descriptions were shortened).
_TOOL_LIST_BUDGET_CHARS = 16_500


def test_the_tool_list_stays_small(db: sqlite3.Connection) -> None:
    """Every session pays for the tool list in tokens, so growth is a
    decision: raise the budget on purpose, with a reason."""
    mcp = _mcp_server(db)

    async def run() -> None:
        async with Client(mcp) as client:
            tools = await client.list_tools()
            size = sum(len(tool.model_dump_json(exclude_none=True)) for tool in tools)
            assert size < _TOOL_LIST_BUDGET_CHARS

    asyncio.run(run())


def test_a_tag_only_search_is_capped_and_a_long_description_is_cut(
    vault: Path, db: sqlite3.Connection
) -> None:
    for i in range(12):
        _write_note(
            vault,
            f"n{i:02}.md",
            f"---\ntitle: N{i}\ntags: [work]\ndescription: {'long ' * 200}\n---\nx",
        )
        upsert_note(db, vault, f"n{i:02}.md")
    mcp = _mcp_server(db)

    async def run() -> None:
        async with Client(mcp) as client:
            result = await client.call_tool("search-notes", {"query": "#work"})
            assert len(result.data) == 10
            assert all(len(hit["description"]) <= 300 for hit in result.data)
            assert result.data[0]["description"].endswith("…")

    asyncio.run(run())
