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
import sqlite3

from cerebrum.index.db import search_hits_for_paths, search_notes
from cerebrum.index.search_query import has_phrase, parse_query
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


def search(
    conn: sqlite3.Connection, query: str, limit: int | None = None
) -> list[SearchHit]:
    """The notes matching `query`, best first, at most `limit`. Takes the
    same queries as `search_notes` (words, `#tag`, `-#tag`) and applies the
    tag filters to every list."""
    parsed = parse_query(query)
    words = re.findall(r"\w+", parsed.text)
    text = " ".join(words)
    if len(text) < MIN_QUERY_CHARS or not embeddings.configured():
        return search_notes(conn, query, limit=limit)

    # Words in quotes ask for those words: meaning then orders the notes
    # keyword search finds, all of them, and adds none.
    quoted = has_phrase(parsed.text)
    any_word = search_notes(conn, query, limit=None if quoted else limit)
    nearest = _nearest(conn, text, parsed.has_tags)
    if quoted:
        found = {hit.path for hit in any_word}
        nearest = [path for path in nearest if path in found]
    if not nearest:
        return any_word[:limit]

    every_word = (
        search_notes(conn, query, limit=CANDIDATES, match_all=True)
        if len(words) > 1
        else any_word[:CANDIDATES]
    )
    hits = {hit.path: hit for hit in (*any_word, *every_word)}
    hits.update(
        (path, hit)
        for path, hit in search_hits_for_paths(
            conn, [path for path in nearest if path not in hits]
        ).items()
        if parsed.matches(hit.tags)
    )
    by_meaning = [path for path in nearest if path in hits][:CANDIDATES]
    # When no note has every word, the partial matches still wait until
    # after the fused list, even if that pushes them past an agent's ten
    # hits: fusing them in their place, on the replay fixture, took the
    # first hit from 29 queries of 36 to 21 (from 5 cross-language queries
    # of 10 to none), as a filler word outranked the note meant.
    fused = fuse([hit.path for hit in every_word], by_meaning, hits)
    ranked = {hit.path for hit in fused}
    return [*fused, *(hit for hit in any_word if hit.path not in ranked)][:limit]


def _nearest(conn: sqlite3.Connection, text: str, has_tags: bool) -> list[str]:
    """The paths of the notes nearest `text` in meaning, nearest first,
    within `MEANING_BAND` of the nearest; none when the query's vector
    can't be had or no note has a vector yet."""
    try:
        query_vector = embeddings.embed_query(text)
    except EmbeddingsUnavailableError:
        return []
    # A tag filter drops some of the nearest notes, so look further.
    reach = CANDIDATES * 4 if has_tags else CANDIDATES
    scored = vectors.nearest_paths(conn, query_vector, embeddings.model_id(), reach)
    if not scored:
        return []
    # The band is measured from the nearest note of the whole vault, before
    # any tag filter: "close" means about as close as the best match, and a
    # filter only narrows that set. Measured inside the filter instead, the
    # nearest tagged note would always come back, however unrelated
    # ("deploy fails #casa" finding the garden note).
    band = scored[0][1] + MEANING_BAND
    return [path for path, distance in scored if distance <= band]


def fuse(
    keyword: list[str], by_meaning: list[str], hits: dict[str, SearchHit]
) -> list[SearchHit]:
    """`hits` ordered by their reciprocal-rank score over the two ranked
    path lists. Equal scores go to the most recently updated note, then
    by path, as keyword search breaks its ties."""
    scores: dict[str, float] = {}
    for ranked in (keyword, by_meaning):
        for rank, path in enumerate(ranked, start=1):
            scores[path] = scores.get(path, 0.0) + 1.0 / (RRF_K + rank)
    return sorted(
        (hits[path] for path in scores),
        key=lambda hit: (
            -scores[hit.path],
            -(hit.updated.timestamp() if hit.updated else float("-inf")),
            hit.path,
        ),
    )
