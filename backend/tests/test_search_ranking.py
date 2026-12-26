"""Search ranking: any-word matching, weights, ties, cap, descriptions."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from cerebrum.index.db import search_notes
from cerebrum.index.indexer import upsert_note
from cerebrum.notes.service import write_note


def _index(vault: Path, db: sqlite3.Connection, notes: dict[str, str]) -> None:
    for path, content in notes.items():
        write_note(vault, path, content)
        upsert_note(db, vault, path)


def test_search_matches_any_word_and_ranks_more_words_first(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(
        vault,
        db,
        {
            "a.md": "---\ntitle: Quarterly budget\n---\nreview of spend.\n",
            "b.md": "---\ntitle: B\n---\njust budget.\n",
            "c.md": "---\ntitle: C\n---\nnothing here.\n",
        },
    )

    assert [h.path for h in search_notes(db, "budget review plan")] == [
        "a.md",
        "b.md",
    ]


def test_a_title_match_outranks_one_body_mention(
    vault: Path, db: sqlite3.Connection
) -> None:
    filler = "lorem ipsum " * 30
    _index(
        vault,
        db,
        {
            "body.md": f"---\ntitle: Notes\n---\n{filler} garden {filler}\n",
            "title.md": f"---\ntitle: Garden\n---\n{filler}\n",
        },
    )

    assert [h.path for h in search_notes(db, "garden")] == ["title.md", "body.md"]


def test_a_title_match_outranks_a_newer_body_only_match(
    vault: Path, db: sqlite3.Connection
) -> None:
    """Rank comes from the score, not from which note was saved last: the
    body-only note is the newer one here."""
    _index(
        vault,
        db,
        {
            "title.md": "---\ntitle: Garden\nupdated: 2026-01-01T00:00:00\n---\nx\n",
            "body.md": "---\ntitle: Notes\nupdated: 2026-12-01T00:00:00\n---\ngarden\n",
        },
    )

    assert [h.path for h in search_notes(db, "garden")] == ["title.md", "body.md"]


def test_a_description_match_outranks_a_body_match(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(
        vault,
        db,
        {
            "desc.md": (
                "---\ntitle: A\ndescription: supplier list\n"
                "updated: 2026-01-01T00:00:00\n---\nx\n"
            ),
            "body.md": "---\ntitle: B\nupdated: 2026-12-01T00:00:00\n---\nsupplier\n",
        },
    )

    assert [h.path for h in search_notes(db, "supplier")] == ["desc.md", "body.md"]


@pytest.mark.parametrize(
    "query", ["budget OR plan", "cats AND dogs", "NOT garden", "OR", "garden NEAR"]
)
def test_operator_words_in_a_query_are_plain_words(
    vault: Path, db: sqlite3.Connection, query: str
) -> None:
    _index(vault, db, {"a.md": "---\ntitle: A\n---\nbudget garden cats\n"})

    search_notes(db, query)  # must not raise an FTS5 syntax error

    assert [h.path for h in search_notes(db, "budget OR plan")] == ["a.md"]


def test_changing_or_removing_a_description_updates_the_index(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(vault, db, {"a.md": "---\ntitle: A\ndescription: supplier\n---\nx\n"})
    assert [h.path for h in search_notes(db, "supplier")] == ["a.md"]

    _index(vault, db, {"a.md": "---\ntitle: A\ndescription: vendor\n---\nx\n"})
    assert not search_notes(db, "supplier")
    assert search_notes(db, "vendor")[0].description == "vendor"

    _index(vault, db, {"a.md": "---\ntitle: A\n---\nx\n"})
    assert not search_notes(db, "vendor")
    assert search_notes(db, "a")[0].description is None


def test_hits_carry_the_description_or_none(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(
        vault,
        db,
        {
            "a.md": "---\ntitle: A\ndescription: Supplier contacts\n---\nx\n",
            "b.md": "---\ntitle: B\n---\nsupplier\n",
        },
    )

    hits = {h.path: h.description for h in search_notes(db, "supplier")}

    assert hits == {"a.md": "Supplier contacts", "b.md": None}


def test_equal_hits_come_newest_first(vault: Path, db: sqlite3.Connection) -> None:
    body = "---\ntitle: Same\nupdated: {when}\n---\nsame body\n"
    _index(
        vault,
        db,
        {
            "old.md": body.format(when="2026-12-01T10:00:00"),
            "new.md": body.format(when="2026-12-10T10:00:00"),
        },
    )

    assert [h.path for h in search_notes(db, "same")] == ["new.md", "old.md"]


def test_equal_hits_without_updated_come_by_file_time(
    vault: Path, db: sqlite3.Connection
) -> None:
    for name, mtime in (("old.md", 1_000_000_000), ("new.md", 1_700_000_000)):
        write_note(vault, name, "---\ntitle: Same\n---\nsame body\n")
        os.utime(vault / name, (mtime, mtime))
        upsert_note(db, vault, name)

    assert [h.path for h in search_notes(db, "same")] == ["new.md", "old.md"]


def test_the_cap_applies_after_the_tag_filter(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(
        vault,
        db,
        {
            f"m{i:02}.md": (
                f"---\ntitle: Meeting {i}\ntags: [{'work' if i < 3 else 'home'}]\n---\n"
                "meeting\n"
            )
            for i in range(12)
        },
    )

    assert len(search_notes(db, "meeting")) == 12
    assert len(search_notes(db, "meeting", limit=10)) == 10
    tagged = search_notes(db, "meeting #work", limit=10)
    assert sorted(h.path for h in tagged) == ["m00.md", "m01.md", "m02.md"]
    assert len(search_notes(db, "meeting -#work", limit=4)) == 4


def test_quoted_words_must_stand_together(vault: Path, db: sqlite3.Connection) -> None:
    _index(
        vault,
        db,
        {
            "phrase.md": "Behind the Garden Shed, a key.\n",
            "turned.md": "A shed garden.\n",
            "apart.md": "The garden has a shed.\n",
        },
    )

    assert [h.path for h in search_notes(db, '"garden shed"')] == ["phrase.md"]
    assert len(search_notes(db, "garden shed")) == 3
    assert len(search_notes(db, '"garden shed" garden')) == 3
    assert [h.path for h in search_notes(db, '"garden shed" key', match_all=True)] == [
        "phrase.md"
    ]


@pytest.mark.parametrize("token", ["ABC-123", "v0.8.0"])
@pytest.mark.parametrize("length", [100, 600])
def test_a_note_holding_an_id_comes_before_those_with_a_part_of_it(
    vault: Path, db: sqlite3.Connection, token: str, length: int
) -> None:
    filler = {f"f{i}.md": f"Plain text about thing{i}. " * 30 for i in range(40)}
    # Short notes with a part of the id in their title, the weightier place.
    parts = {
        f"{name}.md": f"---\ntitle: {name}\n---\nShort.\n"
        for name in ("ABC overview", "Room 123", "Room 8", "Section 0", "ABC123")
    }
    apart = {"apart.md": "ABC no. 123, or 0 of 8, and v0 too.\n"}
    holder = {"holder.md": f"Fixed in {token}. " + "word " * length}
    _index(vault, db, {**filler, **parts, **apart, **holder})

    hits = [h.path for h in search_notes(db, f"{token} fixed")]

    assert hits[0] == "holder.md"
    assert len(hits) > 2  # the notes with a part of it still match


FILLER = "lorem ipsum " * 20


@pytest.mark.parametrize(
    ("query", "exact", "longer"),
    [
        ("cat", "cat", "category"),
        ("cats", "cat", "category"),
        ("API-12", "API-12", "API-120"),
        ("room 3", "room 3", "room 30"),
        ("goals of the q3 plan", "goals of the q3 plan", "goals of the q30 plan"),
        ("word3", "word3", "word39"),
    ],
)
def test_a_note_with_the_very_word_comes_before_longer_ones(
    vault: Path, db: sqlite3.Connection, query: str, exact: str, longer: str
) -> None:
    others = {
        f"note-{letter}.md": f"# Other\n\n{longer} {FILLER}\n" for letter in "abcdefgh"
    }
    _index(vault, db, {"note-x.md": f"# Other\n\n{exact} {FILLER}\n", **others})

    found = [hit.path for hit in search_notes(db, query)]
    assert found[0] == "note-x.md"
    # The others are still found, after it.
    assert len(found) == 9


@pytest.mark.parametrize(
    ("query", "title", "mention"),
    [
        (
            "issue API-12",
            "API-12 login fails",
            "the api was down, an issue for 12 people",
        ),
        ("deploy server", "Deploying the server", "nice to deploy on a server"),
        # Still being typed.
        ("pro", "Projects of the year", "pro and con"),
        ("garden sh", "Garden shed", "sh is a shell"),
    ],
)
def test_a_note_on_the_topic_stays_before_a_passing_mention(
    vault: Path, db: sqlite3.Connection, query: str, title: str, mention: str
) -> None:
    _index(
        vault,
        db,
        {
            "topic.md": f"# {title}\n\n{title}. {FILLER}\n",
            "journal.md": f"# Journal\n\n{FILLER * 8}{mention} {FILLER * 8}\n",
        },
    )
    assert [hit.path for hit in search_notes(db, query)][0] == "topic.md"
