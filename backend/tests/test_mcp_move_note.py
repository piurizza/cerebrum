"""`move-note`: a rename over MCP that keeps every link working."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastmcp import FastMCP

from cerebrum.index.indexer import rebuild_index
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _call, _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")


@pytest.fixture
def garden(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FastMCP]:
    _write_note(vault, "shed.md", "---\ntitle: Shed\n---\n[Plan](plan.md)\n")
    _write_note(vault, "plan.md", "See [the shed](shed.md)\n")
    _write_note(vault, "log.md", "Painted [[shed]]\n")
    _write_note(vault, "other.md", "Nothing here\n")
    attachments = vault / "shed.attachments"
    attachments.mkdir()
    (attachments / "a.png").write_bytes(b"\x89PNG")
    rebuild_index(db, vault)
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    yield _mcp_server(db)
    get_settings.cache_clear()


def _text(vault: Path, path: str) -> str:
    return (vault / path).read_text(encoding="utf-8")


def _error(mcp: FastMCP, path: str, new_path: str) -> str:
    result = _call(
        mcp, "move-note", {"path": path, "new_path": new_path}, raise_on_error=False
    )
    assert result.is_error
    return str(result.content[0].text)


def test_move_note_relinks_and_says_how_many(vault: Path, garden: FastMCP) -> None:
    result = _call(
        garden, "move-note", {"path": "shed.md", "new_path": "projects/Garden shed.md"}
    )

    assert result.content[0].text == (
        "Moved to 'projects/Garden shed.md'; notes relinked: 2"
    )
    assert not (vault / "shed.md").exists()
    assert (vault / "projects" / "Garden shed.attachments" / "a.png").exists()
    assert "(../plan.md)" in _text(vault, "projects/Garden shed.md")
    assert "projects/Garden" in _text(vault, "plan.md")
    assert "[[Garden shed]]" in _text(vault, "log.md")
    # The index follows, for every note the move changed.
    backlinks = _call(garden, "get-backlinks", {"path": "projects/Garden shed.md"})
    assert [note.path for note in backlinks.data.notes] == ["log.md", "plan.md"]
    titles = {n.path: n.title for n in _call(garden, "list-notes", {}).data.notes}
    assert titles["projects/Garden shed.md"] == "Shed"
    assert "shed.md" not in titles


@pytest.mark.parametrize(
    ("path", "new_path"),
    [
        ("./shed.md", "new/shed 2.md"),
        ("new//../shed.md", "new/shed 2.md"),
        ("shed.md", "./new//shed 2.md"),
        ("shed.md", "new/x/../shed 2.md"),
    ],
)
def test_any_spelling_of_a_path_moves_the_same_note(
    vault: Path, garden: FastMCP, path: str, new_path: str
) -> None:
    result = _call(garden, "move-note", {"path": path, "new_path": new_path})

    assert result.content[0].text == "Moved to 'new/shed 2.md'; notes relinked: 2"
    assert "[[shed 2]]" in _text(vault, "log.md")
    listed = [note.path for note in _call(garden, "list-notes", {}).data.notes]
    assert sorted(listed) == ["log.md", "new/shed 2.md", "other.md", "plan.md"]


@pytest.mark.parametrize(
    ("path", "new_path", "said"),
    [
        ("shed.md", "plan.md", "already exists at 'plan.md'"),
        ("shed.md", "shed.md", "already has"),
        ("shed.md", "./shed.md", "already has"),
        ("nope.md", "b.md", "No note exists at 'nope.md'"),
        ("shed.md", "../out.md", "'../out.md' is not a valid note path"),
        ("shed.md", "shed.txt", "'shed.txt' is not a valid note path"),
        ("shed.md", ".hidden/shed.md", "hidden folder"),
        ("broken.md", "fixed.md", "Nothing was moved"),
    ],
)
def test_a_refused_move_changes_nothing(
    vault: Path, garden: FastMCP, path: str, new_path: str, said: str
) -> None:
    _write_note(vault, "broken.md", "---\ntitle: a: b\n---\n[[shed]]\n")
    before = {f: f.read_bytes() for f in vault.rglob("*") if f.is_file()}

    assert said in _error(garden, path, new_path)

    after = {f: f.read_bytes() for f in vault.rglob("*") if f.is_file()}
    assert after == before
