from __future__ import annotations

from fastapi import APIRouter, Depends

from cerebrum.api.deps import get_vault, refuse_unknown_query
from cerebrum.index.db import has_search_words
from cerebrum.notes.models import SearchHit
from cerebrum.search import hybrid
from cerebrum.vaults import VaultRuntime

router = APIRouter()

# The most ranked hits a word search returns. Any-word matching means a
# common word can match most of a large vault; past this many, the rest are
# the weakest matches. A query of only tags is a listing, by path, and keeps
# every note.
SEARCH_LIMIT = 200


@router.get(
    "/search",
    response_model=list[SearchHit],
    dependencies=[Depends(refuse_unknown_query)],
)
def search(q: str = "", vault: VaultRuntime = Depends(get_vault)) -> list[SearchHit]:
    limit = SEARCH_LIMIT if has_search_words(q) else None
    return hybrid.search(vault.conn, q, limit=limit)
