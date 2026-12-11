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
