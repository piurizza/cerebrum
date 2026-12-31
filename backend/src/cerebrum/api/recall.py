"""`POST /api/recall`: the notes that answer a whole prompt. For a hook that
adds them to what an assistant reads; an assistant that searches by itself
writes keywords and has `search-notes`, so no MCP tool offers this."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from cerebrum.api.deps import get_auth_db, get_caller
from cerebrum.api.search import VaultHit, in_turn, in_vault, searchable_vaults
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.review_due import review_due
from cerebrum.search.recall import recall
from cerebrum.search.turns import taking_turns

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


class RecalledNote(VaultHit):
    # The day the note was due to be read again, null when it isn't: what it says may
    # no longer be true.
    review_due: date | None = None


class RecallAnswer(BaseModel):
    notes: list[RecalledNote]


# A POST, so that a prompt of any length fits and stays out of access logs. It
# changes nothing, and `refuse_read_only_writes` lets a read-only token use it.
@router.post("/recall", response_model=RecallAnswer)
@taking_turns
def recall_notes(
    body: RecallRequest,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> RecallAnswer:
    """The notes that answer the prompt, best first; often none. Several vaults
    take turns, and are refused, as in `GET /api/search-vaults`."""
    state = request.app.state
    found = []
    for vault in searchable_vaults(state, auth_db, caller, body.vaults):
        hits = recall(vault.index, body.prompt, body.k)
        due = review_due(auth_db, vault, [hit.path for hit in hits])
        found.append(
            [
                RecalledNote(
                    **in_vault(vault, hit).model_dump(), review_due=due.get(hit.path)
                )
                for hit in hits
            ]
        )
    return RecallAnswer(notes=in_turn(found)[: body.k])
