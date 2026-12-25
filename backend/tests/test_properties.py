"""Searching notes by their frontmatter: `status:open`, `due<2027-01-15`."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum.index.db import search_notes
from cerebrum.index.indexer import rebuild_index, remove_note, upsert_note
from cerebrum.index.properties import list_property_keys, properties_of
from cerebrum.index.search_query import parse_query
from tests.test_mcp_tools import _mcp_server

NOTES = {
    "a.md": "status: open\ndue: 2027-01-10\npriority: 2\nowner: Ann Lee",
    "b.md": "status: Open\ndue: '2027-01-15'\npriority: 10",
    "c.md": "status: in progress\ndue: 2027-01-16T01:00:00+02:00\nowner:",
    "d.md": "Status: done\npeople: [ann, bob]\nteam: {lead: ann}\nDue date: x",
    "e.md": "tags: [work]",
}


@pytest.fixture(name="notes")
def notes_fixture(vault: Path, db: sqlite3.Connection) -> sqlite3.Connection:
    for path, frontmatter in NOTES.items():
        (vault / path).write_text(f"---\n{frontmatter}\n---\nbread", encoding="utf-8")
        upsert_note(db, vault, path)
    return db


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("status:open", "a b"),
        ("STATUS:OPEN", "a b"),
        ('status:"in progress"', "c"),
        ("-status:open", "c d e"),
        ("status:*", "a b c d"),
        ("-status:*", "e"),
        # An empty value is none.
        ("-owner:*", "b c d e"),
        ('owner:"ann  lee"', "a"),
        ("people:bob", "d"),
        ("people:ann -people:bob", ""),
        ("team.lead:ann", "d"),
        ("due-date:x", "d"),
        # A date written as text counts, and a time by its day in UTC.
        ("due<2027-01-15", "a"),
        ("due<=2027-01-15", "a b c"),
        ("due>2027-01-14 due<2027-01-16", "b c"),
        ("due:2027-01-15", "b c"),
        # As numbers, not as text.
        ("priority>2", "b"),
        ("priority>=2", "a b"),
        ("priority:2.0", "a"),
        ("status:open priority<5", "a"),
        ("bread status:done", "d"),
        ("#work -status:*", "e"),
        ("due>2027-01-14T00:00:00Z", "b c"),
        # Inside quotes it is one of the words.
        ('"bread status:open"', ""),
        # No note has it, which is an answer.
        ("-reviewer:* status:done", "d"),
        ("reviewer:*", ""),
    ],
)
def test_a_search_filters_by_property(
    notes: sqlite3.Connection, query: str, found: str
) -> None:
    hits = sorted(hit.path.removesuffix(".md") for hit in search_notes(notes, query))
    assert hits == found.split()


def test_what_no_note_has_as_a_key_stays_words(
    vault: Path, notes: sqlite3.Connection
) -> None:
    text = "see https://example.com at 10:30, error:timeout"
    (vault / "f.md").write_text(text, encoding="utf-8")
    upsert_note(notes, vault, "f.md")
    for query in ("error:timeout", "https://example.com", "10:30", "a<b timeout"):
        assert "f.md" in [hit.path for hit in search_notes(notes, query)], query
    # Nothing to compare with, so words too.
    assert not parse_query("due<soon status:", lambda _: True).filters


@pytest.mark.parametrize(
    ("written", "query"),
    [
        ("done: yes", "done:yes"),
        ("done: No", "done:no"),
        ("done: 'yes'", "done:yes"),
        ("start: 10:30", "start:10:30"),
        ("start: 10:30", "start<11:00"),
        ("zip: 01234", "zip:01234"),
        ("2fa: on", "2fa:on"),
        ("due?: soon", "due?:soon"),
        # The accent typed as a sign of its own.
        ("citta\u0300: Forli\u0300", "città:forlì"),
        ("many: [" + "x, " * 600 + "]\nstatus: open", "status:open"),
        ("big: 0x" + "f" * 5000 + "\nstatus: open", "status:open big:*"),
    ],
)
def test_a_value_is_found_as_it_is_written(
    vault: Path, db: sqlite3.Connection, written: str, query: str
) -> None:
    (vault / "a.md").write_text(f"---\n{written}\n---\n", encoding="utf-8")
    upsert_note(db, vault, "a.md")
    assert [hit.path for hit in search_notes(db, query)] == ["a.md"]


def test_a_title_is_searched_by_its_words(vault: Path, db: sqlite3.Connection) -> None:
    text = "---\ntitle: The budget\n---\n"
    (vault / "a.md").write_text(text, encoding="utf-8")
    upsert_note(db, vault, "a.md")
    assert [hit.path for hit in search_notes(db, "title:budget")] == ["a.md"]


def test_odd_queries_are_answered(notes: sqlite3.Connection) -> None:
    many = " ".join(f"priority>{n}" for n in range(3000))
    for query in (many, "status:\0", "status:\ud800", "st\ud800:x", 'status:"open'):
        search_notes(notes, query)
    assert len(parse_query(many, lambda _: True).filters) == 20


def test_rows_follow_the_note(vault: Path, notes: sqlite3.Connection) -> None:
    (vault / "a.md").write_text("---\nstatus: done\n---\n", encoding="utf-8")
    upsert_note(notes, vault, "a.md")
    remove_note(notes, "d.md")
    assert [hit.path for hit in search_notes(notes, "status:done")] == ["a.md"]
    assert {(k.key, k.notes) for k in list_property_keys(notes, 2)} == {
        ("status", 3),
        ("due", 2),
    }


def test_frontmatter_that_refers_to_itself_is_cut_short() -> None:
    loop: dict[str, object] = {"a": "x"}
    loop["self"] = loop
    wide: object = ["v"]
    for _ in range(40):
        wide = [wide] * 10
    assert ("a", "x", None, None, "x") in properties_of(loop)
    assert len(properties_of({"wide": wide, "n": list(range(10**5))})) <= 500


def test_a_rebuild_fills_the_table_and_keeps_the_vectors(
    vault: Path, notes: sqlite3.Connection
) -> None:
    digest = notes.execute(
        "SELECT content_hash FROM notes WHERE path = 'a.md'"
    ).fetchone()[0]
    with notes:
        notes.execute(
            "INSERT INTO note_vectors VALUES ('a.md', ?, 'model', x'00')", (digest,)
        )
        notes.execute("DELETE FROM properties")
        notes.execute("PRAGMA user_version = 7")
    rebuild_index(notes, vault)

    assert len(search_notes(notes, "status:open")) == 2
    kept = notes.execute("SELECT path, content_hash FROM note_vectors").fetchall()
    assert [tuple(row) for row in kept] == [("a.md", digest)]


def test_over_rest(authenticated_client: TestClient) -> None:
    client = authenticated_client
    for path, frontmatter in NOTES.items():
        client.put(f"/api/notes/{path}", content=f"---\n{frontmatter}\n---\nbread")
    listed = client.get("/api/search", params={"q": "status:open", "limit": 1})
    assert [hit["path"] for hit in listed.json()] == ["a.md"]
    rest = client.get(
        "/api/search",
        params={"q": "status:open", "cursor": listed.headers["X-Next-Cursor"]},
    )
    assert [hit["path"] for hit in rest.json()] == ["b.md"]
    # Words with a filter are ranked, so they take an offset instead.
    ranked = client.get("/api/search", params={"q": "bread status:open"}).json()
    assert {hit["path"] for hit in ranked} == {"a.md", "b.md"}
    keys = client.get("/api/properties").json()
    assert {"key": "status", "notes": 4} in keys


@pytest.mark.usefixtures("mcp_caller")
def test_over_mcp(notes: sqlite3.Connection) -> None:
    async def run() -> list[str]:
        async with Client(_mcp_server(notes)) as client:
            result = await client.call_tool(
                "search-notes", {"query": "bread status:open"}
            )
            return [hit["path"] for hit in result.data]

    assert sorted(asyncio.run(run())) == ["a.md", "b.md"]
