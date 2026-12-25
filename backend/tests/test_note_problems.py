"""A note that can't be read as it should is listed for repair, and stays
findable, instead of vanishing with one line in the server's log."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum.index.db import list_notes, search_notes
from cerebrum.index.indexer import (
    PendingRenameCache,
    apply_watch_batch,
    rebuild_index,
    upsert_note,
)
from cerebrum.index.problems import list_note_problems
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import move_note, read_note, write_note
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _mcp_server

_BROKEN = "---\ntitle: Real\ndescription: one: two\n---\nBody [x](b.md) words\n"
_GOOD = "---\ntitle: Real\n---\nBody words\n"


def _paths(db: sqlite3.Connection) -> list[str]:
    return [problem.path for problem in list_note_problems(db, 100).notes]


def test_a_broken_note_is_found_by_its_text_and_listed_for_repair(
    vault: Path, db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            rebuild_index(db, vault)

    assert [(note.path, note.title) for note in list_notes(db)] == [("a.md", "a")]
    assert [hit.path for hit in search_notes(db, "words")] == ["a.md"]
    assert not search_notes(db, "two")  # the frontmatter isn't its text
    problems = list_note_problems(db, 100)
    assert problems.total == 1
    assert "malformed frontmatter" in problems.notes[0].error
    logged = [record for record in caplog.records if "a.md" in record.getMessage()]
    assert len(logged) == 1
    assert logged[0].exc_info is None


def test_a_note_that_breaks_loses_its_old_row_and_gets_it_back_when_repaired(
    vault: Path, db: sqlite3.Connection
) -> None:
    cache = PendingRenameCache(window_seconds=30)
    file = vault / "a.md"
    file.write_text("---\ntitle: Real\ntags: [x]\n---\nolder text\n", encoding="utf-8")
    apply_watch_batch(db, vault, {"a.md"}, cache)

    file.write_text(_BROKEN, encoding="utf-8")
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert not search_notes(db, "older")
    assert _paths(db) == ["a.md"]
    first_seen = list_note_problems(db, 1).notes[0].first_seen

    file.write_text(_BROKEN.replace("one", "three"), encoding="utf-8")
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert list_note_problems(db, 1).notes[0].first_seen == first_seen

    file.write_text(_GOOD, encoding="utf-8")
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert not _paths(db)
    assert [note.title for note in list_notes(db)] == ["Real"]


@pytest.mark.parametrize("by", ["rescan", "watcher"])
def test_a_deleted_broken_note_leaves_the_list(
    vault: Path, db: sqlite3.Connection, by: str
) -> None:
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")
    upsert_note(db, vault, "a.md")
    (vault / "a.md").unlink()

    if by == "rescan":
        rebuild_index(db, vault)
    else:
        apply_watch_batch(db, vault, {"a.md"}, PendingRenameCache(window_seconds=30))

    assert not _paths(db)


@pytest.mark.parametrize(
    "block",
    [
        "due: 2026-02-30",
        "2024: x",
        "created: soon",
        "a: [",
        "content: x",
        'n: !!int ""',
        "b: !!bool x",
    ],
)
def test_every_kind_of_broken_frontmatter_is_listed(
    vault: Path, db: sqlite3.Connection, block: str
) -> None:
    (vault / "a.md").write_text(f"---\n{block}\n---\nwords\n", encoding="utf-8")

    rebuild_index(db, vault)

    assert _paths(db) == ["a.md"]
    assert [hit.path for hit in search_notes(db, "words")] == ["a.md"]


def test_a_file_that_is_not_utf8_is_listed_and_never_handed_out(
    vault: Path, db: sqlite3.Connection
) -> None:
    raw = "---\ntitle: Caffè\n---\nwords\n".encode("latin-1")
    (vault / "a.md").write_bytes(raw)

    rebuild_index(db, vault)

    assert "invalid UTF-8" in list_note_problems(db, 1).notes[0].error
    assert [hit.path for hit in search_notes(db, "words")] == ["a.md"]
    with pytest.raises(InvalidNoteContentError):
        read_note(vault, "a.md")


def test_a_file_the_server_may_not_read_is_listed_and_logged_once(
    vault: Path,
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (vault / "a.md").write_text(_GOOD, encoding="utf-8")
    real = Path.read_bytes

    def refused(self: Path) -> bytes:
        raise PermissionError(str(self))

    monkeypatch.setattr(Path, "read_bytes", refused)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            rebuild_index(db, vault)
        apply_watch_batch(db, vault, {"a.md"}, PendingRenameCache(window_seconds=30))
    assert len(caplog.records) == 1
    with pytest.raises(InvalidNoteContentError):
        read_note(vault, "a.md")
    assert (_paths(db), list_notes(db)) == (["a.md"], [])
    assert str(vault) not in list_note_problems(db, 1).notes[0].error

    monkeypatch.setattr(Path, "read_bytes", real)
    rebuild_index(db, vault)
    assert (_paths(db), len(list_notes(db))) == ([], 1)


def test_the_list_is_bounded_and_counts_all(
    vault: Path, db: sqlite3.Connection
) -> None:
    for number in range(4):
        (vault / f"n{number}.md").write_text(_BROKEN, encoding="utf-8")
    rebuild_index(db, vault)

    problems = list_note_problems(db, 2)

    assert (problems.total, len(problems.notes)) == (4, 2)


def test_moving_a_broken_note_is_refused_before_anything_moves(vault: Path) -> None:
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")

    with pytest.raises(InvalidNoteContentError):
        move_note(vault, "a.md", "b.md")

    assert os.listdir(vault).count("a.md") == 1
    assert not (vault / "b.md").exists()


def test_a_broken_note_renamed_on_disk_keeps_its_images(
    vault: Path, db: sqlite3.Connection
) -> None:
    (vault / "a.md").write_text(f"{_BROKEN}![](a.attachments/x.png)", encoding="utf-8")
    (vault / "a.attachments").mkdir()
    (vault / "a.attachments" / "x.png").write_bytes(b"png")
    rebuild_index(db, vault)

    (vault / "a.md").rename(vault / "b.md")
    apply_watch_batch(
        db, vault, {"a.md", "b.md"}, PendingRenameCache(window_seconds=30)
    )

    assert (vault / "a.attachments" / "x.png").exists()
    assert _paths(db) == ["b.md"]


def test_a_broken_note_opens_with_its_problem_and_a_save_repairs_it(
    authenticated_client: TestClient, vault: Path
) -> None:
    client = authenticated_client
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")

    opened = client.get("/api/notes/a.md")

    assert opened.status_code == 200
    assert opened.json()["content"] == _BROKEN
    assert opened.json()["title"] == "a"
    assert "malformed frontmatter" in opened.json()["problem"]
    assert client.put("/api/notes/a.md", content=_BROKEN).status_code == 400
    saved = client.put(
        "/api/notes/a.md",
        content=_GOOD,
        headers={"X-Base-Version": opened.json()["version"]},
    )
    assert (saved.status_code, saved.json()["problem"]) == (200, None)


def test_the_api_lists_and_counts_problems(
    authenticated_client: TestClient, vault: Path
) -> None:
    client = authenticated_client
    write_note(vault, "ok.md", "fine")
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")
    db = client.app.state.vaults["default"].conn  # type: ignore[attr-defined]
    rebuild_index(db, vault)

    listed = client.get("/api/note-problems")

    assert listed.json()["total"] == 1
    assert [note["path"] for note in listed.json()["notes"]] == ["a.md"]
    assert client.get("/api/vaults").json()[0]["note_problems"] == 1
    assert client.get("/api/note-problems?limit=501").status_code == 422


@pytest.mark.usefixtures("mcp_caller")
def test_an_agent_reads_a_broken_note_with_its_problem_and_repairs_it(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    (vault / "a.md").write_text(_BROKEN, encoding="utf-8")

    async def run() -> None:
        async with Client(_mcp_server(db)) as client:
            read = await client.call_tool("get-note", {"path": "a.md"})
            assert read.content[0].text == _BROKEN
            assert read.content[1].text.startswith("version: ")
            assert "malformed frontmatter" in read.content[2].text
            await client.call_tool(
                "edit-note",
                {"path": "a.md", "old_text": "one: two", "new_text": "one, two"},
            )

    try:
        asyncio.run(run())
    finally:
        get_settings.cache_clear()
    assert read_note(vault, "a.md").title == "Real"
    assert not _paths(db)
