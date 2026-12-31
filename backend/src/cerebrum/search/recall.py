"""The notes that answer a whole prompt, for a hook that looks notes up before
an assistant reads what the user typed (`POST /api/recall`).

A search box gets a few chosen words; a prompt is mostly words that say nothing
about its subject, and often no note answers it. So the words that many notes have are
dropped, and those of any talk with an assistant (`plain_words.py`) rank the notes but
are no sign that one is meant. Each note has to hold enough of what is left, alone or
in its title. Every limit is relative, to the prompt or to the best note: a `bm25`
score depends on the vault and on the length of the query. `scripts/search_replay.py`
scores the rules."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from cerebrum.index.db import (
    count_notes,
    notes_with,
    ranked_notes,
    snippets_of,
    which_have,
)
from cerebrum.index.index_file import IndexFile
from cerebrum.index.search_query import ID_WEIGHT, QueryTerm, fts_match, ids_in
from cerebrum.notes.models import SearchHit
from cerebrum.search.plain_words import PLAIN_WORDS

# A word in more of the vault's notes than this is dropped. Under a half, since
# the "the" of a vault in two languages is in half of its notes.
COMMON = 0.25
# A word in no more of them than this is rare.
RARE = 0.05
# The part of the prompt's weight that a note must hold, where a word weighs more
# the fewer notes have it, and a plain one nothing. A word in no note weighs the
# most: a prompt of such words is about something else.
ENOUGH = 0.2
# The same where the note has one such word only, a rare one, and not in its title.
ENOUGH_ALONE = 0.4
# A prompt of no more words than this is what to look for, not talk.
SHORT = 3
# So many words in a title and description mean their note, plain ones too, as in
# "How we run the tests", when a word of some length is in the title.
IN_TITLE = 3
SOME_LENGTH = 4
# How many of the best notes are looked at, at least: any talk in the prompt ranks
# them too.
LOOKED_AT = 20
# A long prompt is asked for no more than one of this many words.
LONG = 30
# Notes that score under this part of the best one's score are left out.
WEAK = 0.4
# How many words of a prompt are looked up, half from its start and half from
# its end: what is asked stands there, and a pasted log between them.
MOST_WORDS = 200
LONGEST_WORD = 64
_WORD = re.compile(r"[^\W_]+")
# What is before a word that doesn't start a sentence.
_INSIDE = re.compile(r"[\w,;:][\s\"'“‘«(\[*_–—-]+$")


def recall(index: IndexFile, prompt: str, k: int) -> list[SearchHit]:
    """At most `k` notes that answer `prompt`, best first, often none."""
    terms = _terms(index, prompt)
    wanted = [[term.match] for term in terms if term.notes for _ in range(term.times)]
    hits = ranked_notes(index, wanted, max(LOOKED_AT, 4 * k)) if wanted else []
    if not hits:
        return []
    has = _terms_of(index, hits, terms)
    in_title = _terms_of(index, hits, terms, in_title=True)
    said = _WORD.findall(prompt.lower())
    meant = _meant(terms, has, in_title, short=len(said) <= SHORT) | {
        hit.path for hit in hits if _is_named(hit.title, said, len(in_title[hit.path]))
    }
    best = max((hit.score or 0.0 for hit in hits if hit.path in meant), default=0.0)
    kept = []
    for hit in hits:
        strong = hit.path in meant and (hit.score or 0.0) >= WEAK * best
        if strong or any(term.names_note for term in has[hit.path]):
            hit.match = "all" if len(has[hit.path]) == len(terms) else "some"
            kept.append(hit)
    kept = kept[:k]
    around = snippets_of(
        index, fts_match(wanted, match_all=False), [hit.path for hit in kept]
    )
    for hit in kept:
        hit.snippet = around.get(hit.path)
    return kept


@dataclass(frozen=True)
class _Term:
    """A word or an id of the prompt that is not common."""

    match: QueryTerm
    # How often it counts.
    times: int
    # How many notes have it.
    notes: int
    # Higher the fewer they are, as in `bm25`. 0 for a word of any talk.
    weight: float
    rare: bool
    # Whether it is an id such as `ABC-123`, or `!245` in a few notes: a note
    # that has it is meant, whatever else the prompt says. `1.5` is only a
    # number.
    names_note: bool = False
    # Whether it was written as the name of somebody or something.
    name: bool = False


def _meant(
    terms: list[_Term],
    has: dict[str, list[_Term]],
    in_title: dict[str, list[_Term]],
    *,
    short: bool,
) -> set[str]:
    """The notes that the prompt is about, of those that `has` gives the terms of."""
    weights = [term.weight for term in terms if term.weight]
    whole = sum(weights) * min(1.0, LONG / max(1, len(weights)))
    return {
        path
        for path, found in has.items()
        if _is_meant(found, in_title[path], whole, short=short)
    }


def _is_named(title: str, said: list[str], in_title: int) -> bool:
    """Whether a prompt of the words `said` has the title, or enough of it.
    `in_title` of its terms are in the title and the description."""
    words = _WORD.findall(title.lower())
    if PLAIN_WORDS.issuperset(words) and len(said) > LONG:
        # Somewhere in a long prompt, any talk has them.
        return len(words) > 1 and f" {' '.join(words)} " in f" {' '.join(said)} "
    if words and set(words).issubset(said) and (len(words) > 1 or len(said) <= SHORT):
        return True
    starts = tuple(word for word in said if len(word) >= SOME_LENGTH)
    return in_title >= IN_TITLE and any(word.startswith(starts) for word in words)


def _is_meant(
    found: list[_Term], in_title: list[_Term], whole: float, *, short: bool
) -> bool:
    """Whether the prompt is about a note that has `found` of its terms, and
    `in_title` of them in its title or description. `whole` is what all weigh."""
    telling = [term for term in found if term.weight]
    titled = [term for term in in_title if term.weight]
    if any(term.rare for term in titled):
        return True
    if short and telling:
        return True
    if any(term.rare and term.name for term in telling):
        return True
    holds = sum(term.weight for term in telling)
    if len(telling) > 1 or titled:
        return holds >= ENOUGH * whole
    return any(term.rare for term in telling) and holds >= ENOUGH_ALONE * whole


def _terms(index: IndexFile, prompt: str) -> list[_Term]:
    total = count_notes(index)
    # With only a few notes, no word can be called common.
    common = max(3, int(total * COMMON))
    few = max(1, int(total * RARE))

    def look_up(texts: list[str], *, starts: bool = False) -> dict[str, _Term]:
        """By text, those that are not common."""
        matches = [QueryTerm(text, starts) for text in texts]
        return {
            match.text: _Term(
                match,
                times=1,
                notes=notes,
                weight=math.log(1 + (total - notes + 0.5) / (notes + 0.5)),
                rare=notes <= few,
            )
            for match, notes in zip(
                matches, notes_with(index, matches, common), strict=True
            )
            if notes <= common
        }

    terms = []
    ids = ids_in(prompt)
    names = _names_in(prompt)
    for token, found in look_up(ids).items():
        if not found.notes:
            continue
        named = any(char.isalpha() for char in token)
        if token[0] in "#!" and found.notes <= max(3, few):
            named = True
        terms.append(replace(found, times=ID_WEIGHT, names_note=named))
        # The words of any other id count as words.
        prompt = prompt.replace(token, " ")
    words = _outer(_WORD.findall(prompt.lower()))
    # A word may go on, as in search. One that starts many others ("car":
    # card, care, carry) still counts by itself where it is rare, unless it
    # is as short as "my" or "me".
    found_words = look_up(words, starts=True)
    alone = look_up([w for w in words if w not in found_words and len(w) > 2])
    found_words |= {
        word: term for word, term in alone.items() if term.rare and term.notes
    }
    return terms + [
        replace(found_words[word], weight=0.0)
        if word in PLAIN_WORDS
        else replace(found_words[word], name=word in names)
        for word in words
        if word in found_words
    ]


def _names_in(prompt: str) -> set[str]:
    """The words with a capital letter inside a sentence, in lower case. None where
    most words have one, as in a title."""
    capital = [word for word in _WORD.finditer(prompt) if word[0][0].isupper()]
    if 2 * len(capital) > len(_WORD.findall(prompt)):
        return set()
    return {
        word[0].lower()
        for word in capital
        if _INSIDE.search(prompt[max(0, word.start() - 6) : word.start()])
    }


def _terms_of(
    index: IndexFile,
    hits: list[SearchHit],
    terms: list[_Term],
    *,
    in_title: bool = False,
) -> dict[str, list[_Term]]:
    """By path, those of `terms` that the note has, or has in its title."""
    terms = [term for term in terms if term.notes]
    having = which_have(
        index,
        [term.match for term in terms],
        [hit.path for hit in hits],
        in_title=in_title,
    )
    return {
        hit.path: [
            term for term, paths in zip(terms, having, strict=True) if hit.path in paths
        ]
        for hit in hits
    }


def _outer(words: list[str]) -> list[str]:
    """The distinct `words`, without the middle ones of a great many."""
    distinct = [word for word in dict.fromkeys(words) if len(word) <= LONGEST_WORD]
    if len(distinct) <= MOST_WORDS:
        return distinct
    return distinct[: MOST_WORDS // 2] + distinct[-MOST_WORDS // 2 :]
