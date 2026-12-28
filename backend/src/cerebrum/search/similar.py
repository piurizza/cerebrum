"""Whether a note just made says what another one says already."""

from __future__ import annotations

import re
from collections import Counter

from cerebrum.index.db import ranked_notes
from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.search_query import QueryTerm

# The part of all their words that two notes share when they say nearly the
# same. Two filled in from one template mostly stay under it.
ALIKE = 0.7
# Fewer words say too little to compare.
FEWEST_WORDS = 8
# The longest words are the rarest, more or less, and enough to find the note by.
_SEARCHED = 12
_CANDIDATES = 20
_COMPARED = 5
# Daily notes and lists that repeat are alike and are meant to be.
_DATED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def similar_note(index: IndexFile, path: str, templates_folder: str = "") -> str | None:
    """The indexed note most like the one at `path`, None when none is nearly
    the same. Dated notes and templates are not compared."""
    templates = templates_folder.strip("/") + "/"

    def is_meant_to_repeat(note: str) -> bool:
        return _DATED.search(note) is not None or note.startswith(templates)

    if is_meant_to_repeat(path):
        return None
    words = _words_of(index, [path]).get(path)
    if words is None or words.total() < FEWEST_WORDS:
        return None
    longest = sorted(words, key=lambda word: (-len(word), word))[:_SEARCHED]
    terms = [[QueryTerm(word)] for word in longest]
    found = [hit.path for hit in ranked_notes(index, terms, _CANDIDATES)]
    others = _words_of(
        index,
        [other for other in found if other != path and not is_meant_to_repeat(other)][
            :_COMPARED
        ],
    )
    likeness = {other: _likeness(words, theirs) for other, theirs in others.items()}
    best = max(likeness, key=lambda other: likeness[other], default=None)
    return best if best is not None and likeness[best] >= ALIKE else None


def _words_of(index: IndexFile, paths: list[str]) -> dict[str, Counter[str]]:
    """The words of the notes at `paths`, title and description included."""
    marks = ",".join("?" * len(paths))
    with index.reading() as conn:
        rows = read_rows(
            conn,
            "SELECT n.path, f.title, f.body FROM notes AS n"
            " JOIN notes_fts AS f ON f.rowid = n.id"
            f" WHERE n.path IN ({marks})",  # noqa: S608 -- placeholders
            paths,
        )
    return {
        row["path"]: Counter(
            re.findall(r"\w+", f"{row['title']}\n{row['body']}".lower())
        )
        for row in rows
    }


def _likeness(one: Counter[str], other: Counter[str]) -> float:
    """The words both have, out of all of either."""
    return (one & other).total() / (one | other).total()
