"""The notes that answer a whole prompt, for a hook that looks notes up before
an assistant reads what the user typed (`POST /api/recall`).

A search box gets a few chosen words; a prompt is mostly words that say nothing
about its subject, and often no note answers it. So common words are dropped,
and the best note has to hold enough of what is left: if it doesn't, nothing
answers the prompt, and at most that one note is given. Every limit is
relative, to the prompt or to the best note: a `bm25` score depends on the
vault and on the length of the query. `scripts/search_replay.py` scores the
rules; the numbers below were set on its prompts."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from cerebrum.index.db import count_notes, paths_with, ranked_notes, snippets_of
from cerebrum.index.index_file import IndexFile
from cerebrum.index.search_query import ID_WEIGHT, ids_in
from cerebrum.notes.models import SearchHit

# A word in more of the vault's notes than this is dropped. Under a half, since
# the "the" of a vault in two languages is in half of its notes.
COMMON = 0.25
# A word in no more of them than this is rare: enough to give the best note.
RARE = 0.05
# The part of the prompt's weight that the best note must hold, where a word weighs
# more the fewer notes have it. A word in no note weighs the most: a prompt of
# such words is about something else.
ENOUGH = 0.2
# A long prompt is asked for no more than one of this many words.
LONG = 30
# Notes that score under this part of the best one's score are left out.
WEAK = 0.4
# How many words of a prompt are looked up, half from its start and half from
# its end: what is asked stands there, and a pasted log between them.
MOST_WORDS = 200
LONGEST_WORD = 64


def recall(index: IndexFile, prompt: str, k: int) -> list[SearchHit]:
    """At most `k` notes that answer `prompt`, best first, often none."""
    terms = _terms(index, prompt)
    match = " OR ".join(
        term.match for term in terms if term.notes for _ in range(term.times)
    )
    hits = ranked_notes(index, match, 4 * k) if match else []
    if not hits:
        return []
    has = {hit.path: [term for term in terms if hit.path in term.notes] for hit in hits}
    holds = {path: sum(term.weight for term in found) for path, found in has.items()}
    # Not simply the first: a short note with one of the words in its title
    # ranks above a long one that has them all.
    best = max(hits, key=lambda hit: holds[hit.path])
    needed = ENOUGH * sum(term.weight for term in terms) * min(1.0, LONG / len(terms))
    answered = holds[best.path] >= needed
    kept = []
    for hit in hits:
        if hit is best:
            meant = answered or any(term.rare for term in has[hit.path])
        else:
            meant = answered and (hit.score or 0.0) >= WEAK * (hits[0].score or 0.0)
        if meant or any(term.names_note for term in has[hit.path]):
            hit.match = "all" if len(has[hit.path]) == len(terms) else "some"
            kept.append(hit)
    kept = kept[:k]
    around = snippets_of(index, match, [hit.path for hit in kept])
    for hit in kept:
        hit.snippet = around.get(hit.path)
    return kept


@dataclass(frozen=True)
class _Term:
    """A word or an id of the prompt that is not common."""

    # The FTS5 query for it, and how often that counts.
    match: str
    times: int
    # The paths of the notes that have it.
    notes: set[str]
    # Higher the fewer they are, as in `bm25`.
    weight: float
    rare: bool
    # Whether it is an id such as `ABC-123`, or `!245` in a few notes: a note
    # that has it is meant, whatever else the prompt says. `1.5` is only a
    # number.
    names_note: bool = False


def _terms(index: IndexFile, prompt: str) -> list[_Term]:
    total = count_notes(index)
    # With only a few notes, no word can be called common.
    common = max(3, int(total * COMMON))
    few = max(1, int(total * RARE))

    def term(match: str, *, is_id: bool = False, named: bool = False) -> _Term | None:
        notes = paths_with(index, match, common + 1)
        if len(notes) > common:
            return None
        weight = math.log(1 + (total - len(notes) + 0.5) / (len(notes) + 0.5))
        rare = len(notes) <= few
        times = ID_WEIGHT if is_id else 1
        return _Term(match, times, notes, weight, rare, named)

    terms = []
    for token in ids_in(prompt):
        found = term(
            f'"{token}"', is_id=True, named=any(char.isalpha() for char in token)
        )
        if found and found.notes:
            if token[0] in "#!" and len(found.notes) <= max(3, few):
                found = replace(found, names_note=True)
            terms.append(found)
            # The words of any other id count as words.
            prompt = prompt.replace(token, " ")
    for word in _outer(re.findall(r"[^\W_]+", prompt.lower())):
        # A word may go on, as in search. One that starts many others ("car":
        # card, care, carry) still counts by itself where it is rare, unless it
        # is as short as "my" or "me".
        found = term(f'"{word}"*')
        if found is None and len(word) > 2:
            alone = term(f'"{word}"')
            found = alone if alone and alone.rare and alone.notes else None
        if found:
            terms.append(found)
    return terms


def _outer(words: list[str]) -> list[str]:
    """The distinct `words`, without the middle ones of a great many."""
    distinct = [word for word in dict.fromkeys(words) if len(word) <= LONGEST_WORD]
    if len(distinct) <= MOST_WORDS:
        return distinct
    return distinct[: MOST_WORDS // 2] + distinct[-MOST_WORDS // 2 :]
