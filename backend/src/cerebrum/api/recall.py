"""`POST /api/recall`: the notes that answer a whole prompt. For a hook that
adds them to what an assistant reads; an assistant that searches by itself
writes keywords and has `search-notes`, so no MCP tool offers this."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from cerebrum.api.deps import get_auth_db, get_caller
from cerebrum.api.search import VaultHit, in_turn, in_vault, searchable_vaults
from cerebrum.auth import Caller
from cerebrum.search.recall import recall

router = APIRouter()


class RecallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: Annotated[
        str, Field(max_length=1_000_000, description="The prompt, as it was typed.")
    ]
    k: Annotated[
        int, Field(ge=1, le=20, description="The most notes to return, in all.")
    ] = 5
    vaults: Annotated[
        list[Annotated[str, Field(min_length=1)]] | None,
        Field(
            min_length=1,
            description="The vaults to look in, by name: the main vault if left out.",
        ),
    ] = None


class RecallAnswer(BaseModel):
    notes: list[VaultHit]


# A POST, so that a prompt of any length fits and stays out of access logs. It
# changes nothing, and `refuse_read_only_writes` lets a read-only token use it.
@router.post("/recall", response_model=RecallAnswer)
def recall_notes(
    body: RecallRequest,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> RecallAnswer:
    """The notes that answer the prompt, best first; often none. Several vaults
    take turns, and are refused, as in `GET /api/search-vaults`."""
    state = request.app.state
    names = body.vaults or [state.default_vault]
    found = [
        [(vault, hit) for hit in recall(vault.conn, body.prompt, body.k)]
        for vault in searchable_vaults(state, auth_db, caller, names)
    ]
    return RecallAnswer(
        notes=[in_vault(vault, hit) for vault, hit in in_turn(found)[: body.k]]
    )
