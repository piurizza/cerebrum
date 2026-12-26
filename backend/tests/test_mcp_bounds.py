"""No MCP answer outgrows an agent's context: every list comes a page at a
time, and what still gets too long is refused with a way to narrow it."""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastmcp import FastMCP
from fastmcp.client.client import CallToolResult

from cerebrum.index.db import write_lock
from cerebrum.index.indexer import remove_note, upsert_note
from cerebrum.mcp.context import MAX_ANSWER_CHARS
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _call, _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


@pytest.fixture
def mcp(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FastMCP]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    yield _mcp_server(db)
    get_settings.cache_clear()


def _insert_notes(conn: sqlite3.Connection, paths: list[str], mtime: float = 0) -> None:
    """Index rows alone, without files: enough for the tools that read the
    index, and quick for thousands."""
    with write_lock, conn:
        conn.executemany(
            "INSERT INTO notes (path, title, tags, content_hash, mtime)"
            " VALUES (?, ?, '[\"garden\"]', '', ?)",
            [(path, f"The note at {path}", mtime) for path in paths],
        )


def _insert_links(conn: sqlite3.Connection, links: list[tuple[str, str]]) -> None:
    with write_lock, conn:
        conn.executemany(
            "INSERT INTO links (source_path, target_path) VALUES (?, ?)", links
        )


def _paths(result: CallToolResult) -> list[str]:
    assert result.structured_content is not None
    return [note["path"] for note in result.structured_content["notes"]]


def _structured(result: CallToolResult) -> dict[str, object]:
    assert result.structured_content is not None
    return result.structured_content


def _error(result: CallToolResult) -> str:
    assert result.is_error
    return str(result.content[0].text)


def test_ten_thousand_notes_stay_under_the_limit_in_every_read_tool(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    paths = [f"projects/area-{i % 20:02}/note-{i:05}.md" for i in range(10_000)]
    _insert_notes(db, paths)
    hub = paths[0]
    _insert_links(db, [(path, hub) for path in paths[1:]])
    _insert_links(db, list(zip(paths, paths[1:], strict=False))[1:])

    for tool, args in [
        ("list-notes", {}),
        ("list-notes", {"limit": 500}),
        ("get-backlinks", {"path": hub, "limit": 500}),
        ("get-graph", {}),
        ("get-graph", {"path": hub, "depth": 3}),
    ]:
        result = _call(mcp, tool, args)
        assert len(result.content[0].text) < MAX_ANSWER_CHARS, tool

    assert _structured(_call(mcp, "list-notes", {}))["total"] == 10_000


def test_paging_gives_every_note_once_while_notes_come_and_go(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    paths = [f"n{i:02}.md" for i in range(25)]
    _insert_notes(db, paths)
    seen: list[str] = []
    cursor: object = None
    for step in range(3):
        page = _call(mcp, "list-notes", {"limit": 10, "cursor": cursor})
        seen += _paths(page)
        cursor = _structured(page).get("next_cursor")
        if step == 0:
            # One before the page's end, one after it, and the note the
            # cursor names removed.
            _insert_notes(db, ["a.md", "n155.md"])
            remove_note(db, "n09.md")

    assert cursor is None
    assert seen == sorted([*paths, "n155.md"])


def test_backlinks_page_by_the_same_cursor(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    _insert_notes(db, ["hub.md", "a.md", "b.md", "c.md"])
    _insert_links(db, [("c.md", "hub.md"), ("a.md", "hub.md"), ("b.md", "hub.md")])

    first = _call(mcp, "get-backlinks", {"path": "hub.md", "limit": 2})
    cursor = _structured(first)["next_cursor"]
    last = _call(mcp, "get-backlinks", {"path": "hub.md", "limit": 2, "cursor": cursor})

    assert _paths(first) == ["a.md", "b.md"]
    assert _paths(last) == ["c.md"]
    assert _structured(last)["total"] == 3
    assert "next_cursor" not in _structured(last)


def _forged(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "nonsense",
        "é",
        _forged("note"),
        _forged(["note"]),
        _forged(["note", 3]),
        _forged(["task", "a.md"]),
        _forged(["note", "\ud800"]),
    ],
)
def test_a_cursor_the_list_did_not_give_is_refused(mcp: FastMCP, cursor: str) -> None:
    result = _call(mcp, "list-notes", {"cursor": cursor}, raise_on_error=False)

    assert "start again" in _error(result)


@pytest.mark.parametrize("tool", ["list-notes", "get-backlinks"])
@pytest.mark.parametrize("limit", [0, 501])
def test_a_limit_out_of_range_is_refused_not_clamped(
    mcp: FastMCP, tool: str, limit: int
) -> None:
    args = {"limit": limit} | ({"path": "a.md"} if tool == "get-backlinks" else {})

    assert _call(mcp, tool, args, raise_on_error=False).is_error


def test_folder_takes_its_subfolders_and_nothing_beside_it(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    _insert_notes(db, ["a/x.md", "a/b/y.md", "a.md", "a-b/z.md", "ab/z.md", "a0.md"])

    for folder in ("a", "a/", "/a"):
        result = _call(mcp, "list-notes", {"folder": folder})
        assert _paths(result) == ["a/b/y.md", "a/x.md"]
        assert _structured(result)["total"] == 2


def test_changed_since_counts_the_moment_itself_and_notes_that_failed(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    noon = datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp()
    _insert_notes(db, ["before.md"], noon - 1)
    _insert_notes(db, ["at.md"], noon)
    _insert_notes(db, ["failed.md"], -1)

    for since in (
        "2026-12-01T12:00:00Z",
        "2026-12-01T12:00:00",
        "2026-12-01T13:00:00+01:00",
    ):
        result = _call(mcp, "list-notes", {"changed_since": since})
        assert _paths(result) == ["at.md", "failed.md"]


def _nodes(result: CallToolResult) -> list[str]:
    return [node.path for node in result.data.nodes]


def test_get_graph_shows_the_surroundings_of_a_note(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    _insert_notes(db, ["a.md", "b.md", "c.md", "d.md", "e.md"])
    # In both directions: b links to a, b to c, c to d and to a missing note.
    _insert_links(
        db,
        [("b.md", "a.md"), ("b.md", "c.md"), ("c.md", "d.md"), ("c.md", "ghost.md")],
    )

    one = _call(mcp, "get-graph", {"path": "a.md"})
    two = _call(mcp, "get-graph", {"path": "a.md", "depth": 2})
    ghost = _call(mcp, "get-graph", {"path": "ghost.md"})
    alone = _call(mcp, "get-graph", {"path": "e.md"})
    missing = _call(mcp, "get-graph", {"path": "no.md"}, raise_on_error=False)

    assert _nodes(one) == ["a.md", "b.md"]
    assert [(e.source, e.target) for e in one.data.edges] == [("b.md", "a.md")]
    assert one.data.truncated is None
    assert _nodes(two) == ["a.md", "b.md", "c.md"]
    assert _nodes(ghost) == ["ghost.md", "c.md"]
    assert _nodes(alone) == ["e.md"]
    assert "No note exists at 'no.md'" in _error(missing)
    assert _call(
        mcp, "get-graph", {"path": "a.md", "depth": 4}, raise_on_error=False
    ).is_error


def test_a_large_graph_is_cut_and_says_how_to_narrow(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    leaves = [f"leaf-{i:03}.md" for i in range(250)]
    _insert_notes(db, ["alone.md", "zz-hub.md", *leaves])
    _insert_links(db, [(leaf, "zz-hub.md") for leaf in leaves])

    whole = _call(mcp, "get-graph", {})
    around = _call(mcp, "get-graph", {"path": "zz-hub.md"})

    for result, hint in ((whole, "`path`"), (around, "get-backlinks")):
        nodes = _nodes(result)
        assert len(nodes) == 200
        assert nodes[0] == "zz-hub.md"
        assert "alone.md" not in nodes
        # No edge to a note that was left out.
        assert len(result.data.edges) == 199
        assert hint in result.data.truncated
        assert "lower `depth`" not in result.data.truncated
    assert "200 of 252" in whole.data.truncated
    assert "200 of 251" in around.data.truncated


def test_notes_that_all_link_to_each_other_are_cut_not_refused(
    db: sqlite3.Connection, mcp: FastMCP
) -> None:
    paths = [f"projects/area/note-{i:03}.md" for i in range(60)]
    _insert_notes(db, paths)
    _insert_links(db, [(a, b) for a in paths for b in paths])

    for args in ({}, {"path": paths[7]}, {"path": paths[7], "depth": 2}):
        result = _call(mcp, "get-graph", args)
        nodes = _nodes(result)
        assert 10 < len(nodes) < 60
        assert len(result.data.edges) <= 1_000
        # All the links between the notes shown, their own included.
        assert len(result.data.edges) == len(nodes) ** 2
        assert f"{len(nodes)} of 60" in result.data.truncated
        assert ("lower `depth`" in result.data.truncated) == ("depth" in args)
        if args:
            assert nodes[0] == paths[7]


def test_a_long_note_with_broken_frontmatter_says_only_what_works(
    vault: Path, mcp: FastMCP
) -> None:
    _write_note(vault, "long.md", "---\ntitle: a: b\n---\n" + "x" * 200_000)

    result = _call(mcp, "get-note", {"path": "long.md", "max_chars": 190_000})

    said = " ".join(block.text for block in result.content[1:])
    assert "Raise max_chars" not in said
    assert "frontmatter" in said
    assert "version:" not in said


def test_a_long_note_is_cut_says_so_and_has_no_version(
    vault: Path, mcp: FastMCP
) -> None:
    text = "---\ntitle: Long\n---\n" + "x" * 100_000
    _write_note(vault, "long.md", text)

    cut = _call(mcp, "get-note", {"path": "long.md"})
    whole = _call(mcp, "get-note", {"path": "long.md", "max_chars": len(text)})

    assert cut.content[0].text == text[:100_000]
    assert f"100000 of {len(text)}" in cut.content[1].text
    assert not any("version:" in block.text for block in cut.content)
    assert whole.content[0].text == text
    assert whole.content[1].text.startswith("version: ")


def test_an_answer_that_is_still_too_long_is_refused_with_a_way_to_narrow(
    vault: Path, db: sqlite3.Connection, mcp: FastMCP
) -> None:
    _write_note(vault, "a.md", f"- [ ] {'long ' * 1_000}\n" * 60)
    upsert_note(db, vault, "a.md")

    refused = _error(_call(mcp, "list-tasks", {}, raise_on_error=False))

    assert str(MAX_ANSWER_CHARS) in refused
    assert "lower `limit`" in refused
    assert not _call(mcp, "list-tasks", {"limit": 10}).is_error
