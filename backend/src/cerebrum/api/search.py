from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from cerebrum.api.deps import get_scope, get_vault, refuse_unknown_query
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    set_next_cursor,
)
from cerebrum.index.db import has_search_words, snippets
from cerebrum.index.paging import tagged_notes_page
from cerebrum.index.scope import NoteScope
from cerebrum.notes.models import SearchHit
from cerebrum.search import hybrid
from cerebrum.vaults import VaultRuntime

router = APIRouter()

# The most ranked hits a word search returns. Any-word matching means a
# common word can match most of a large vault; past this many, the rest are
# the weakest matches. A query of only tags is a listing, by path, and keeps
# every note unless the caller asks for a page.
SEARCH_LIMIT = 200


# How far into the ranked hits `offset` reaches.
MAX_OFFSET = 10_000

MODE_HEADER = "X-Search-Mode"
MEANING_SKIPPED_HEADER = "X-Search-Meaning-Skipped"

_HEADERS_DOC: dict[int | str, dict[str, Any]] = {
    200: {
        "headers": {
            **NEXT_CURSOR_DOC[200]["headers"],
            MODE_HEADER: {
                "description": "The mode used: `keyword`, `hybrid` or `meaning`.",
                "schema": {"type": "string"},
            },
            MEANING_SKIPPED_HEADER: {
                "description": (
                    "Why search by meaning, asked for or on by default, was "
                    "not used; the hits are then those of `keyword`."
                ),
                "schema": {"type": "string"},
            },
        }
    }
}


@router.get(
    "/search",
    response_model=list[SearchHit],
    responses=_HEADERS_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
# The arguments are the query, its filters and the page, each optional.
def search(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    response: Response,
    q: str = "",
    mode: Annotated[
        hybrid.Mode | None,
        Query(
            description=(
                "`keyword`, `hybrid` (keyword and meaning together) or "
                "`meaning`. Without it, `hybrid` where search by meaning is "
                "set up."
            )
        ),
    ] = None,
    limit: Annotated[
        int | None,
        Query(
            ge=1,
            le=500,
            description=(
                "The most to return. Without it, everything for a search of "
                f"tags alone; a search with words never gives over {SEARCH_LIMIT}."
            ),
        ),
    ] = None,
    offset: Annotated[
        int,
        Query(
            ge=0,
            le=MAX_OFFSET,
            description=(
                "How many of the best hits to pass over. Only for a search with words."
            ),
        ),
    ] = 0,
    cursor: CursorParam = None,
    scope: NoteScope = Depends(get_scope),
    vault: VaultRuntime = Depends(get_vault),
) -> list[SearchHit]:
    if not has_search_words(q):
        if offset:
            raise HTTPException(
                status_code=422,
                detail="A search of tags alone takes a cursor, not an offset",
            )
        hits, next_cursor = tagged_notes_page(
            vault.conn, q, limit=limit, cursor=cursor, scope=scope
        )
        set_next_cursor(response, next_cursor)
        return hits
    if cursor is not None:
        # Ranked hits have no fixed place to go on from.
        raise HTTPException(
            status_code=422, detail="Only a search of tags alone takes a cursor"
        )
    most = min(limit or SEARCH_LIMIT, SEARCH_LIMIT)
    answer = hybrid.answer(vault.conn, q, offset + most, mode=mode, scope=scope)
    response.headers[MODE_HEADER] = answer.mode or "keyword"
    if answer.skipped is not None:
        response.headers[MEANING_SKIPPED_HEADER] = answer.skipped
    hits = answer.hits[offset:]
    around = snippets(vault.conn, q, [hit.path for hit in hits])
    for hit in hits:
        hit.snippet = around.get(hit.path)
    return hits
