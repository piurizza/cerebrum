from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from cerebrum.accounts.service import NotFoundError
from cerebrum.accounts.tokens import (
    AgentTokenRefusedError,
    ApiTokenMeta,
    create_api_token,
    list_api_tokens,
    revoke_api_token,
)
from cerebrum.activity import record_token_created, record_token_revoked
from cerebrum.api.deps import get_auth_db, get_caller, require_full_caller
from cerebrum.auth import Caller

# A read-only token can neither list, mint nor revoke tokens (KTD4): it
# could otherwise mint itself a full one.
router = APIRouter(dependencies=[Depends(require_full_caller)])


class CreateApiTokenRequest(BaseModel):
    name: str
    # A token that may only read notes (R8).
    read_only: bool = False


class CreateApiTokenResponse(ApiTokenMeta):
    """`ApiTokenMeta` plus the plaintext token -- the only response in
    this module that ever includes it. Every other route (`GET /tokens`,
    and `ApiTokenMeta` itself) carries metadata only."""

    token: str


@router.post("/tokens", response_model=CreateApiTokenResponse, status_code=201)
def create_token(
    body: CreateApiTokenRequest,
    identity: str = Depends(require_full_caller),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreateApiTokenResponse:
    try:
        token, meta = create_api_token(
            int(identity), body.name, auth_db, read_only=body.read_only
        )
    except AgentTokenRefusedError as exc:
        raise HTTPException(
            status_code=403,
            detail=(
                "An agent account can't create tokens; "
                "an admin creates them in Settings"
            ),
        ) from exc
    record_token_created(auth_db, caller, int(identity), meta)
    return CreateApiTokenResponse(token=token, **meta.model_dump())


@router.get("/tokens", response_model=list[ApiTokenMeta])
def list_tokens(
    identity: str = Depends(require_full_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[ApiTokenMeta]:
    return list_api_tokens(int(identity), auth_db)


@router.delete("/tokens/{token_id}", status_code=204)
def delete_token(
    token_id: int,
    identity: str = Depends(require_full_caller),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    try:
        revoke_api_token(int(identity), token_id, auth_db)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Token not found") from exc
    record_token_revoked(auth_db, caller, int(identity), token_id)
    return Response(status_code=204)
