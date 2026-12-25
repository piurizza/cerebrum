from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.datastructures import State

from cerebrum.accounts.service import NotFoundError
from cerebrum.accounts.tokens import (
    AgentTokenRefusedError,
    ApiTokenMeta,
    TokenLimits,
    create_api_token,
    list_api_tokens,
    revoke_api_token,
)
from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import require_vault_id
from cerebrum.activity import record_token_created, record_token_revoked
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    refuse_expiring,
    require_full_caller,
)
from cerebrum.api.errors import Refusal
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings_store import MAX_TOKEN_DAYS, current_settings
from cerebrum.vaults import VaultRuntime, caller_role, management_role

# A token only for notes can neither list, mint nor revoke tokens (KTD4): it
# could otherwise mint itself a full one. One with an end date only lists them.
router = APIRouter(
    dependencies=[Depends(require_full_caller), Depends(refuse_expiring)]
)


class TokenLifetime(BaseModel):
    # Days until it stops working; null is never.
    expires_in_days: int | None = Field(None, ge=1, le=MAX_TOKEN_DAYS, strict=True)

    def expires_at(self) -> datetime | None:
        """When the token ends, or 422 when that is later than the instance
        lets it."""
        longest = current_settings().instance.token_max_days.value
        days = self.expires_in_days
        if longest and (days is None or days > longest):
            raise HTTPException(
                status_code=422,
                detail=f"A token here must end within {longest} days (expires_in_days)",
            )
        return None if days is None else datetime.now(UTC) + timedelta(days=days)


class CreateApiTokenRequest(TokenLifetime):
    name: str
    # A token that may only read notes (R8).
    read_only: bool = False
    # The names of the only vaults it is for; null is every vault its account
    # may use, now and later. Such a token manages no tokens, accounts,
    # vaults or settings.
    vaults: list[str] | None = Field(None, min_length=1, max_length=100)


class CreateApiTokenResponse(ApiTokenMeta):
    """`ApiTokenMeta` plus the plaintext token -- the only response in
    this module that ever includes it. Every other route (`GET /tokens`,
    and `ApiTokenMeta` itself) carries metadata only."""

    token: str


def limits_of(
    body: CreateApiTokenRequest,
    state: State,
    caller: Caller,
    auth_db: sqlite3.Connection,
    *,
    for_agent: bool = False,
) -> TokenLimits:
    """The limits a new token is asked to have. 404 for a vault the caller may
    not use, as for one that doesn't exist. An admin who makes one `for_agent`
    names any vault they manage."""
    vaults = None
    if body.vaults is not None:
        runtimes: dict[str, VaultRuntime] = state.vaults
        keys = []
        for name in dict.fromkeys(body.vaults):
            runtime = runtimes.get(name)
            role = None
            if runtime is not None and not runtime.removed:
                role = (
                    management_role(auth_db, caller.user_id, runtime)
                    if for_agent
                    else caller_role(auth_db, caller, runtime)
                )
            if runtime is None or role is None:
                raise Refusal(404, f"Vault not found: {name}", "vault_not_found")
            keys.append(rule_key(runtime.config))
        with auth_write_lock:
            vaults = tuple(require_vault_id(auth_db, key) for key in keys)
    return TokenLimits(body.read_only, body.expires_at(), vaults)


@router.post(
    "/tokens",
    response_model=CreateApiTokenResponse,
    status_code=201,
)
def create_token(
    body: CreateApiTokenRequest,
    request: Request,
    identity: str = Depends(require_full_caller),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreateApiTokenResponse:
    try:
        token, meta = create_api_token(
            int(identity),
            body.name,
            auth_db,
            limits_of(body, request.app.state, caller, auth_db),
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
