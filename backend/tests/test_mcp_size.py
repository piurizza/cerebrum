"""What an agent pays for through MCP: the tool list and search hits."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from fastmcp import Client

from cerebrum.index.indexer import upsert_note
from cerebrum.mcp.notes_tools import _named_hit
from cerebrum.notes.models import SearchHit
from tests.test_mcp_tools import _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


def test_search_hits_leave_out_what_is_empty_and_the_created_date(
    vault: Path, db: sqlite3.Connection
) -> None:
    _write_note(vault, "plain.md", "---\ntitle: Plain\n---\nkeyword")
    _write_note(
        vault,
        "full.md",
        "---\ntitle: All of it\ntags: [work]\ndescription: About it\n"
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
            # The file's name says the title.
            assert hits["plain.md"] == {"path": "plain.md"}
            assert hits["full.md"] == {
                "path": "full.md",
                "title": "All of it",
                "tags": ["work"],
                "updated": "2026-12-02",
                "description": "About it",
            }

    asyncio.run(run())


# About 3,700 tokens for the whole tool list, with the output schemas that many
# clients don't show the model.
_TOOL_LIST_BUDGET_CHARS = 15_000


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


def test_after_the_fifth_hit_only_the_name_is_left(
    vault: Path, db: sqlite3.Connection
) -> None:
    for i in range(7):
        words = "keyword " * (20 - i)
        _write_note(
            vault,
            f"team-note-{i}.md",
            f"---\ntitle: {'Team Note' if i % 2 else 'Plan'} {i}\n"
            f"description: About {i}\n"
            f"{'superseded_by: team-note-1.md' if i == 0 else ''}\n---\n{words}",
        )
        upsert_note(db, vault, f"team-note-{i}.md")
    mcp = _mcp_server(db)

    async def run() -> None:
        async with Client(mcp) as client:
            result = await client.call_tool("search-notes", {"query": "keyword"})
            assert len(result.data) == 7
            assert all("description" in hit for hit in result.data[:5])
            for hit in result.data[5:]:
                number = hit["path"][-4]
                named = {} if int(number) % 2 else {"title": f"Plan {number}"}
                replaced = {"superseded_by": "team-note-1.md"} if number == "0" else {}
                assert hit == {
                    "path": f"team-note-{number}.md",
                    **named,
                    **replaced,
                }
            assert result.data[-1]["path"] == "team-note-0.md"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("path", "title", "is_said"),
    [
        ("work/team-note.md", "Team Note", True),
        ("caf\u00e9_plan.md", "Cafe\u0301 plan", True),
        ("c.md", "C++", False),
        ("20-26-11.md", "2026-1-1", False),
        ("\U0001f525.md", "\U0001f389", False),
        ("\u0915\u0932.md", "\u0915\u0932\u093e", False),
    ],
)
def test_a_title_is_left_out_only_when_the_name_says_it(
    path: str, title: str, is_said: bool
) -> None:
    hit = SearchHit(
        path=path, title=title, tags=[], created=None, updated=None, description=None
    )
    assert _named_hit(hit) == {"path": path, **({} if is_said else {"title": title})}


def test_a_listed_note_has_nothing_empty_and_no_title_twice(
    vault: Path, db: sqlite3.Connection
) -> None:
    _write_note(vault, "team-note.md", "# Team Note\n\n[x](full.md)")
    _write_note(
        vault,
        "full.md",
        "---\ntitle: All of it\ntags: [work]\ncreated: 2026-12-01T10:00:00\n---\nx",
    )
    for path in ("team-note.md", "full.md"):
        upsert_note(db, vault, path)
    mcp = _mcp_server(db)

    async def run() -> None:
        async with Client(mcp) as client:
            listed = await client.call_tool("list-notes", {})
            full, plain = listed.data["notes"]
            assert plain == {"path": "team-note.md"}
            assert full.pop("created").startswith("2026-12-01T10:00:00")
            assert full == {"path": "full.md", "title": "All of it", "tags": ["work"]}
            assert listed.data.keys() == {"notes", "total"}
            linked = await client.call_tool("get-backlinks", {"path": "full.md"})
            assert linked.data == {"notes": [plain], "total": 1}

    asyncio.run(run())
