from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from cerebrum.api.deps import get_vault, refuse_unknown_query
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    set_next_cursor,
)
from cerebrum.index.db import has_search_words
from cerebrum.index.paging import tagged_notes_page
from cerebrum.notes.models import SearchHit
from cerebrum.search import hybrid
from cerebrum.vaults import VaultRuntime

router = APIRouter()

# The most ranked hits a word search returns. Any-word matching means a
# common word can match most of a large vault; past this many, the rest are
# the weakest matches. A query of only tags is a listing, by path, and keeps
# every note unless the caller asks for a page.
SEARCH_LIMIT = 200


@router.get(
    "/search",
    response_model=list[SearchHit],
    responses=NEXT_CURSOR_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
def search(
    response: Response,
    q: str = "",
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
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[SearchHit]:
    if has_search_words(q):
        if cursor is not None:
            # Ranked hits have no fixed place to go on from.
            raise HTTPException(
                status_code=422, detail="Only a search of tags alone takes a cursor"
            )
        most = min(limit or SEARCH_LIMIT, SEARCH_LIMIT)
        return hybrid.search(vault.conn, q, limit=most)
    hits, next_cursor = tagged_notes_page(vault.conn, q, limit=limit, cursor=cursor)
    set_next_cursor(response, next_cursor)
    return hits
