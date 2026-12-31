"""Search by keyword and by meaning, merged into one ranked list (U5).

A word query, when an embeddings endpoint is configured, ranks notes three
ways: by meaning (the notes whose vectors are nearest the query's, within
`MEANING_BAND` of the nearest), by the
keyword matches that have every word of the query, and by the keyword
matches that have any of them (the 0.7 search).

The first two are merged by reciprocal rank fusion (KTD6): a note scores
`1 / (RRF_K + rank)` in each list it is on, and the scores add up. Fusion
needs no common scale between bm25 and cosine distance, and a note found
both ways rises above one found either way. An exact match -- every word,
and close in meaning -- comes first.

Notes matching only some of the words come after the fused list, in keyword
order. On the replay fixture (`scripts/search_replay.py`) counting them in
the fusion, even at a quarter of the weight, cost a third of the first hits
for paraphrased and cross-language queries: a note matching one word, or a
filler word like "per" or "the", outranked the note meant. Listing them
after keeps every note keyword search finds, so a search never returns
fewer notes than before (R4).

When meaning can't help -- no endpoint, the endpoint down, no vectors yet,
a query of one character, a query of only tags -- the keyword search's
answer is returned unchanged, in its own order (R3, AE3).

A query with words in quotes finds only what keyword search finds; meaning
helps to order it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Literal

from cerebrum.index.db import (
    has_search_words,
    parse_for,
    paths_with_every_word,
    replaced_notes,
    search_hits_for_paths,
    search_notes,
)
from cerebrum.index.index_file import IndexFile
from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.index.search_query import has_phrase
from cerebrum.index.spelling import corrected_query
from cerebrum.notes.models import SearchHit
from cerebrum.search import embeddings, vectors
from cerebrum.search.embeddings import EmbeddingsUnavailableError

# How many notes the meaning and the every-word lists bring to the fusion.
CANDIDATES = 50
# Reciprocal rank fusion's constant: larger flattens the gap between ranks.
# The replay fixture scores the same from 10 to 60; 60 is the usual choice.
RRF_K = 60
# A query this short has no meaning to embed ("a", "x").
MIN_QUERY_CHARS = 2
# Notes found by meaning are kept only this close to the nearest one (in
# cosine distance): the vector search always has nearest notes, even for a
# query nothing in the vault is about. On the replay fixture with the
# default model every expected note is within 0.04 of the nearest, and the
# band cuts the average answer from every note to a third, with the same
# first hits. A model whose distances spread wider keeps fewer.
MEANING_BAND = 0.04


Mode = Literal["keyword", "hybrid", "meaning"]
Skipped = Literal[
    "it is not set up",
    "the embeddings service did not answer",
    "no note has been read for it yet",
    "the query is too short",
]


@dataclass(frozen=True)
class Answer:
    hits: list[SearchHit]
    # How the hits were found; None for a listing by filters.
    mode: Mode | None
    # Why meaning, asked for or on by default, had no part in it.
    skipped: Skipped | None = None
    # The query with words spelled as the notes have them, when only that found
    # any.
    corrected: str | None = None


class _MeaningSkippedError(Exception):
    def __init__(self, reason: Skipped) -> None:
        super().__init__(reason)
        self.reason: Skipped = reason


def search(index: IndexFile, query: str, limit: int | None = None) -> list[SearchHit]:
    """The hits of `answer`, in the instance's own mode."""
    return answer(index, query, limit).hits


# The arguments are the query, its filters and how to search, each optional.
def answer(  # pylint: disable=too-many-arguments
    index: IndexFile,
    query: str,
    limit: int | None = None,
    *,
    mode: Mode | None = None,
    scope: NoteScope = EVERY_NOTE,
    correct: bool = True,
) -> Answer:
    """The notes in `scope` matching `query`, best first, at most `limit`.
    Takes the same queries as `search_notes` (words, `#tag`, `key:value`)
    and applies the filters to every list. Without a `mode` it is `hybrid`
    where search by meaning is set up and `keyword` elsewhere. When meaning
    can't help, the answer is the keyword one and says why. A note that another
    one replaced (`superseded_by`) comes last. A query with words that finds
    nothing is tried again with the nearest words the notes have, unless
    `correct` is False."""
    found = _answer(index, query, limit, mode, scope)
    if correct and not found.hits and found.mode in ("keyword", "hybrid"):
        other = corrected_query(index, query, scope)
        if other is not None:
            second = _answer(index, other, limit, mode, scope)
            if second.hits:
                found = replace(second, corrected=other)
    replaced = replaced_notes(index, [hit.path for hit in found.hits])
    for hit in found.hits:
        hit.superseded_by = replaced.get(hit.path)
    return found


def _answer(
    index: IndexFile,
    query: str,
    limit: int | None,
    mode: Mode | None,
    scope: NoteScope,
) -> Answer:
    if not has_search_words(index, query, scope):
        return Answer(search_notes(index, query, limit, scope=scope), None)
    if mode is None:
        mode = "hybrid" if embeddings.configured() else "keyword"
    skipped: Skipped | None = None
    if mode != "keyword":
        try:
            hits = _by_meaning(index, query, limit, mode, scope)
            if mode == "hybrid":
                _say_which_have_every_word(index, query, hits, scope)
            return Answer(hits, mode)
        except _MeaningSkippedError as exc:
            skipped = exc.reason
    hits = search_notes(index, query, limit, scope=scope)
    _say_which_have_every_word(index, query, hits, scope)
    return Answer(hits, "keyword", skipped)


def _say_which_have_every_word(
    index: IndexFile, query: str, hits: list[SearchHit], scope: NoteScope
) -> None:
    """Set each hit's `match`, unless only its meaning brought it here."""
    if all(hit.match in ("all", "some") for hit in hits):
        return
    whole = paths_with_every_word(index, query, [hit.path for hit in hits], scope)
    for hit in hits:
        if hit.path in whole:
            hit.match = "all"
        elif hit.match is None:
            hit.match = "some"


def _by_meaning(
    index: IndexFile,
    query: str,
    limit: int | None,
    mode: Mode,
    scope: NoteScope,
) -> list[SearchHit]:
    """The answer in a mode that uses meaning."""
    nearest = _nearest(index, query, scope)
    # Words in quotes ask for those words: meaning then orders the notes
    # keyword search finds, all of them, and adds none.
    quoted = has_phrase(parse_for(index, query, scope).text)
    any_word: list[SearchHit] = []
    if quoted or mode == "hybrid":
        any_word = search_notes(index, query, None if quoted else limit, scope=scope)
    if quoted:
        found = {hit.path for hit in any_word}
        nearest = [near for near in nearest if near[0].path in found]
        if not nearest and mode == "hybrid":
            return any_word[:limit]
    nearest = nearest[:CANDIDATES]
    if mode == "meaning":
        for hit, nearness in nearest:
            hit.score, hit.match = nearness, "meaning"
        return _replaced_last(index, [hit for hit, _ in nearest])[:limit]

    every_word = _every_word(index, query, limit, scope)
    ranked = fuse(every_word[:CANDIDATES], [hit for hit, _ in nearest])
    listed = {hit.path for hit in ranked}
    for rank, hit in enumerate(every_word, start=1):
        if hit.path not in listed:
            hit.score = 1.0 / (RRF_K + rank)
            ranked.append(hit)
            listed.add(hit.path)
    # When no note has every word, the partial matches still wait until
    # after the fused list, even if that pushes them past an agent's ten
    # hits: fusing them in their place, on the replay fixture, took the
    # first hit from 29 queries of 36 to 21 (from 5 cross-language queries
    # of 10 to none), as a filler word outranked the note meant.
    for hit in any_word:
        if hit.path not in listed:
            ranked.append(hit)
    return _replaced_last(index, ranked)[:limit]


def _replaced_last(index: IndexFile, hits: list[SearchHit]) -> list[SearchHit]:
    replaced = replaced_notes(index, [hit.path for hit in hits])
    return sorted(hits, key=lambda hit: hit.path in replaced)


def _every_word(
    index: IndexFile, query: str, limit: int | None, scope: NoteScope
) -> list[SearchHit]:
    """The notes with every word of `query`: as many as are returned, so that
    whatever comes after the fused list has only some of the words. Those past
    the candidates don't take part in the fusion, or their places would depend
    on `limit`."""
    # One word is all of them, and the any-word search ranks it better when it
    # is an id such as `!245`.
    several = len(re.findall(r"\w+", parse_for(index, query, scope).text)) > 1
    enough = None if limit is None else max(limit, CANDIDATES)
    return search_notes(index, query, enough, match_all=several, scope=scope)


def _nearest(
    index: IndexFile, query: str, scope: NoteScope
) -> list[tuple[SearchHit, float]]:
    """The notes nearest `query` in meaning, nearest first, within
    `MEANING_BAND` of the nearest, each with its cosine similarity."""
    parsed = parse_for(index, query, scope)
    scope = scope.narrowed(parsed.filters)
    text = " ".join(re.findall(r"\w+", parsed.text))
    if not embeddings.configured():
        raise _MeaningSkippedError("it is not set up")
    if len(text) < MIN_QUERY_CHARS:
        raise _MeaningSkippedError("the query is too short")
    try:
        query_vector = embeddings.embed_query(text)
    except EmbeddingsUnavailableError as exc:
        raise _MeaningSkippedError("the embeddings service did not answer") from exc
    # A filter drops some of the nearest notes, so look at all of them.
    narrowed = parsed.has_tags or has_phrase(parsed.text) or not scope.is_everything
    scored = vectors.nearest_paths(
        index, query_vector, embeddings.model_id(), None if narrowed else CANDIDATES
    )
    if not scored:
        raise _MeaningSkippedError("no note has been read for it yet")
    # The band is measured from the nearest note of the whole vault, before
    # any filter: "close" means about as close as the best match, and a
    # filter only narrows that set. Measured inside the filter instead, the
    # nearest tagged note would always come back, however unrelated
    # ("deploy fails #casa" finding the garden note).
    band = scored[0][1] + MEANING_BAND
    near = [(path, distance) for path, distance in scored if distance <= band]
    hits = search_hits_for_paths(index, [path for path, _ in near], scope)
    return [
        (hits[path], 1.0 - distance)
        for path, distance in near
        if path in hits and parsed.matches(hits[path].tags)
    ]


def fuse(keyword: list[SearchHit], by_meaning: list[SearchHit]) -> list[SearchHit]:
    """The hits of both ranked lists, ordered by their reciprocal-rank
    score. Equal scores go to the most recently updated note, then by path,
    as keyword search breaks its ties."""
    hits = {hit.path: hit for hit in (*by_meaning, *keyword)}
    scores: dict[str, float] = {}
    for ranked in (keyword, by_meaning):
        for rank, hit in enumerate(ranked, start=1):
            scores[hit.path] = scores.get(hit.path, 0.0) + 1.0 / (RRF_K + rank)
    for hit in by_meaning:
        hits[hit.path].match = "meaning"
    for path, hit in hits.items():
        hit.score = scores[path]
    return sorted(
        hits.values(),
        key=lambda hit: (
            -scores[hit.path],
            -(hit.updated.timestamp() if hit.updated else float("-inf")),
            hit.path,
        ),
    )
