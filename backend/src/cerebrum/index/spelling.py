"""A second try for a search that found nothing: each of its words becomes the
nearest word the notes have, so `kuberntes` finds "Kubernetes"."""

from __future__ import annotations

import re
import sqlite3

from cerebrum.index.db import parse_for
from cerebrum.index.index_file import IndexFile
from cerebrum.index.scope import NoteScope
from cerebrum.index.search_query import has_phrase

# A shorter word has too many neighbours.
_SHORTEST = 4
# From here on two letters may be wrong, one below.
_LONG = 8
# A pasted text is not a word spelled wrong, and each word is compared with
# every known one.
_MOST_WORDS = 5
_LONGEST = 40
# What a stem of the index can be the stem of. A query is stemmed again, so
# the search needs a word, not the stem: "deploi" is from "deploy".
_ENDINGS = (("", ""), ("i", "y"), ("", "e"), ("", "s"), ("", "ing"))


def corrected_query(index: IndexFile, query: str, scope: NoteScope) -> str | None:
    """`query` with the words no note has replaced by the nearest that one has.
    None where a word has no near one, or stands in quotes: those ask for
    exactly these letters."""
    text = parse_for(index, query, scope).text
    words = list(dict.fromkeys(re.findall(r"\w+", text)))
    if has_phrase(text) or not 0 < len(words) <= _MOST_WORDS:
        return None
    wrong = [
        word for word in words if word.isalpha() and _SHORTEST <= len(word) <= _LONGEST
    ]
    if not wrong:
        return None
    stems = _stems(wrong)
    wanted = [
        (stem, 2 if len(word) >= _LONG else 1)
        for word, stem in zip(wrong, stems, strict=True)
    ]
    changed = query
    for word, (stem, most), known in zip(
        wrong, wanted, _known_words(index, wanted), strict=True
    ):
        near = _nearest(index, stem, most, known)
        # Not in a tag, a property or an address.
        alone = rf"(?<![\w#:<>=./-]){re.escape(word)}(?![\w:<>=/-])"
        if near is not None:
            changed = re.sub(alone, near, changed)
    return changed if changed != query else None


def _known_words(
    index: IndexFile, wanted: list[tuple[str, int]]
) -> list[list[tuple[str, int]]]:
    """For each stem and number of letters, the words of the index that may be at
    most that far from it, with the number of notes that have each."""
    with index.reading() as conn:
        if index.words is not None:
            found = [index.words.near(conn, stem, most) for stem, most in wanted]
            near = [words for words in found if words is not None]
            if len(near) == len(wanted):
                return near
        # As one text: tens of thousands of rows would each wait for Python's lock
        # while other searches run.
        [text] = conn.execute(
            "SELECT group_concat(doc || ' ' || term, char(10)) FROM temp.note_words"
            " WHERE length(term) BETWEEN ? AND ?",
            (
                min(len(stem) - most for stem, most in wanted),
                max(len(stem) + most for stem, most in wanted),
            ),
        ).fetchone()
    pairs = (line.split(" ", 1) for line in (text or "").split("\n") if line)
    return [[(term, int(notes)) for notes, term in pairs]] * len(wanted)


def _nearest(
    index: IndexFile, stem: str, most: int, known: list[tuple[str, int]]
) -> str | None:
    near = []
    for term, notes in known:
        if abs(len(term) - len(stem)) > most or not term.isalpha():
            continue
        if (wrong := _distance(stem, term, most)) <= most:
            near.append((wrong, -notes, term))
    for _, _, term in sorted(near)[:5]:
        forms = [
            term.removesuffix(cut) + end for cut, end in _ENDINGS if term.endswith(cut)
        ]
        for form, stem_again in zip(forms, _stems(forms), strict=True):
            if stem_again == term:
                return _as_written(index, form)
    return None


def _as_written(index: IndexFile, form: str) -> str:
    """The word as a note has it, for the person to read: "Kubernetes" where
    `form` is "kubernet"."""
    with index.reading() as conn:
        row = conn.execute(
            "SELECT snippet(notes_fts, -1, char(2), char(3), '', 1) FROM notes_fts"
            " WHERE notes_fts MATCH ? LIMIT 1",
            (f'"{form}"',),
        ).fetchone()
    marked = re.search("\x02(\\w+)\x03", row[0]) if row else None
    return marked[1] if marked else form


def _stems(words: list[str]) -> list[str]:
    """Each of `words`, single ones, as the index has it."""
    with sqlite3.connect(":memory:") as own:
        own.execute("CREATE VIRTUAL TABLE t USING fts5(w, tokenize='porter')")
        own.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, instance)")
        own.executemany("INSERT INTO t (rowid, w) VALUES (?, ?)", enumerate(words))
        stems = dict(own.execute("SELECT doc, term FROM v"))
    own.close()
    return [stems.get(number, word) for number, word in enumerate(words)]


def _distance(one: str, other: str, most: int) -> int:
    """How many letters to add, drop, change or swap with the next one to get
    from `one` to `other`; anything above `most` when it is more than that."""
    # Every letter that only one of them has costs at least half a change.
    if len(set(one) ^ set(other)) > 2 * most:
        return most + 1
    before: list[int] = []
    row = list(range(len(other) + 1))
    for i, letter in enumerate(one, start=1):
        older, before, row = before, row, [i]
        for j, wanted in enumerate(other, start=1):
            cost = min(before[j] + 1, row[-1] + 1, before[j - 1] + (letter != wanted))
            if i > 1 and j > 1 and letter == other[j - 2] and one[i - 2] == wanted:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > most:
            return most + 1
    return row[-1]
