from __future__ import annotations

from fastapi import APIRouter, Depends

from cerebrum.api.deps import get_vault
from cerebrum.index.db import search_notes
from cerebrum.notes.models import SearchHit
from cerebrum.vaults import VaultRuntime

router = APIRouter()


@router.get("/search", response_model=list[SearchHit])
def search(q: str = "", vault: VaultRuntime = Depends(get_vault)) -> list[SearchHit]:
    return search_notes(vault.conn, q)
