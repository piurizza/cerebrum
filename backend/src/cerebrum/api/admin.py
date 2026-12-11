from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.datastructures import State

from cerebrum.accounts.admin import (
    AccountSummary,
    NewAgent,
    create_agent_account,
    create_agent_token,
    create_invite,
    deactivate_account,
    list_account_tokens,
    list_accounts,
    reassign_responsible_person,
)
from cerebrum.accounts.service import (
    ForbiddenError,
    NotFoundError,
    UsernameTakenError,
)
from cerebrum.accounts.tokens import ApiTokenMeta, revoke_api_token
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY, rule_key
from cerebrum.accounts.vault_rules import (
    VaultRule,
    delete_vault_rule,
    list_vault_rules,
    set_vault_rule,
)
from cerebrum.activity import (
    record_admin_activity,
    record_token_created,
    record_token_revoked,
)
from cerebrum.api.deps import get_auth_db, get_caller, require_admin
from cerebrum.api.tokens import CreateApiTokenRequest, CreateApiTokenResponse
from cerebrum.auth import Caller
from cerebrum.settings import AccessLevel
from cerebrum.vaults import VaultRuntime

router = APIRouter()

_ACCOUNT_NOT_FOUND = "Account not found"
_VAULT_NOT_FOUND = "Vault not found"


@router.get("/accounts", response_model=list[AccountSummary])
def list_accounts_route(
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[AccountSummary]:
    return list_accounts(auth_db)


class CreateInviteResponse(BaseModel):
    """The plaintext invite token -- shown exactly once, same treatment
    `api/tokens.py`'s `CreateApiTokenResponse` gives a freshly minted
    personal API token."""

    token: str


@router.post("/invites", response_model=CreateInviteResponse, status_code=201)
def create_invite_route(
    identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreateInviteResponse:
    token = create_invite(int(identity), auth_db)
    record_admin_activity(auth_db, caller, "invite-created")
    return CreateInviteResponse(token=token)


@router.post("/accounts/{account_id}/deactivate", status_code=204)
def deactivate_account_route(
    account_id: int,
    identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    try:
        deactivate_account(int(identity), account_id, auth_db)
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db, caller, "account-deactivated", detail={"account_id": account_id}
    )
    return Response(status_code=204)


# Vault rules (KTD1). The API names every vault by its current name; the
# main vault's rules are stored under `@main`, so they follow a rename.


def _served_vault(state: State, vault: str) -> VaultRuntime:
    """The served vault named `vault`, or 404: a rule is only set on a
    vault the server has."""
    runtime: VaultRuntime | None = state.vaults.get(vault)
    if runtime is None:
        raise HTTPException(status_code=404, detail=_VAULT_NOT_FOUND)
    return runtime


@router.get("/vault-rules", response_model=list[VaultRule])
def list_vault_rules_route(
    request: Request,
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[VaultRule]:
    return list_vault_rules(auth_db, request.app.state.default_vault)


class SetVaultRuleRequest(BaseModel):
    role: AccessLevel


@router.put("/vault-rules/{user_id}/{vault}", response_model=VaultRule)
# Each argument is a path value, the body or a dependency FastAPI injects.
def set_vault_rule_route(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    user_id: int,
    vault: str,
    body: SetVaultRuleRequest,
    request: Request,
    _identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRule:
    runtime = _served_vault(request.app.state, vault)
    try:
        set_vault_rule(auth_db, user_id, rule_key(runtime.config), body.role)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=_ACCOUNT_NOT_FOUND) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db,
        caller,
        "access-rule-set",
        runtime.config.name,
        {"account_id": user_id, "role": body.role},
    )
    return VaultRule(user_id=user_id, vault=vault, role=body.role)


@router.delete("/vault-rules/{user_id}/{vault}", status_code=204)
def delete_vault_rule_route(
    user_id: int,
    vault: str,
    request: Request,
    _identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """Any vault name a rule can be listed under, served or not, so a rule
    on a vault the server no longer has can still be removed. The reserved
    `@main` is not a vault name: the main vault is named by its name."""
    if vault == MAIN_VAULT_KEY:
        raise HTTPException(status_code=404, detail=_VAULT_NOT_FOUND)
    key = MAIN_VAULT_KEY if vault == request.app.state.default_vault else vault
    delete_vault_rule(auth_db, user_id, key)
    record_admin_activity(
        auth_db, caller, "access-rule-removed", vault, {"account_id": user_id}
    )
    return Response(status_code=204)


# Agent accounts (KTD6) and account-scoped tokens (KTD7).


class CreateAgentRequest(BaseModel):
    username: str = Field(min_length=1)
    # The name of the agent's first token.
    token_name: str = Field(min_length=1)
    # A first token that may only read notes (R8).
    read_only: bool = False
    # The one vault the agent is made for, by name.
    vault: str
    role: Literal["read", "write"] = "write"


class CreateAgentResponse(CreateApiTokenResponse):
    """The first token, its plaintext shown once, and the new account."""

    account: AccountSummary


@router.post("/accounts/agents", response_model=CreateAgentResponse, status_code=201)
def create_agent_route(
    body: CreateAgentRequest,
    request: Request,
    identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreateAgentResponse:
    runtime = _served_vault(request.app.state, body.vault)
    try:
        agent = NewAgent(
            username=body.username,
            token_name=body.token_name,
            read_only=body.read_only,
            vault_key=rule_key(runtime.config),
            role=body.role,
        )
        account, token, meta = create_agent_account(int(identity), agent, auth_db)
    except UsernameTakenError as exc:
        raise HTTPException(status_code=409, detail="Username already taken") from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db,
        caller,
        "agent-created",
        runtime.config.name,
        {
            "account_id": account.id,
            "username": account.username,
            "token_id": meta.id,
            "token_name": meta.name,
            "read_only": meta.read_only,
            "role": body.role,
        },
    )
    return CreateAgentResponse(token=token, account=account, **meta.model_dump())


class SetResponsiblePersonRequest(BaseModel):
    # Required, and never null: an agent always has a person (R9).
    responsible_user_id: int


@router.put("/accounts/{account_id}/responsible-person", response_model=AccountSummary)
def set_responsible_person_route(
    account_id: int,
    body: SetResponsiblePersonRequest,
    _identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> AccountSummary:
    """Hand an agent account to another active person -- the way back for
    agents stopped by their person's deactivation (R27)."""
    try:
        before, agent = reassign_responsible_person(
            account_id, body.responsible_user_id, auth_db
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=_ACCOUNT_NOT_FOUND) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db,
        caller,
        "agent-responsible-changed",
        detail={
            "account_id": account_id,
            "from": before,
            "to": body.responsible_user_id,
        },
    )
    return agent


@router.get("/accounts/{account_id}/tokens", response_model=list[ApiTokenMeta])
def list_account_tokens_route(
    account_id: int,
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[ApiTokenMeta]:
    try:
        return list_account_tokens(account_id, auth_db)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=_ACCOUNT_NOT_FOUND) from exc


@router.post(
    "/accounts/{account_id}/tokens",
    response_model=CreateApiTokenResponse,
    status_code=201,
)
def create_account_token_route(
    account_id: int,
    body: CreateApiTokenRequest,
    identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreateApiTokenResponse:
    try:
        token, meta = create_agent_token(
            int(identity), account_id, body.name, auth_db, read_only=body.read_only
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=_ACCOUNT_NOT_FOUND) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_token_created(auth_db, caller, account_id, meta)
    return CreateApiTokenResponse(token=token, **meta.model_dump())


@router.delete("/accounts/{account_id}/tokens/{token_id}", status_code=204)
def revoke_account_token_route(
    account_id: int,
    token_id: int,
    _identity: str = Depends(require_admin),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    try:
        revoke_api_token(account_id, token_id, auth_db)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="Token not found") from exc
    record_token_revoked(auth_db, caller, account_id, token_id)
    return Response(status_code=204)
