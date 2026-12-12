"""Who may use a vault, set by the vault's own people (R25, R26, R30,
KTD17, KTD18, KTD20): its rules and default access by an owner, its review
period by a maintainer, each for that vault only. An admin counts as owner
of every vault, so these routes also serve them.

An access change is made by a person -- from a signed-in session or a
person's API token, the token named in the activity log -- never by an
agent's token, even one that carries an admin flag, and never by a
read-only token."""

from __future__ import annotations

import dataclasses
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from cerebrum.accounts.directory import AccountDirectoryEntry, list_account_directory
from cerebrum.accounts.service import ForbiddenError, NotFoundError, can_sign_in
from cerebrum.accounts.vault_access import at_least, rule_key, vault_role
from cerebrum.accounts.vault_policy import (
    VaultPolicy,
    get_vault_policy,
    set_access_without_rule,
    set_review_period,
)
from cerebrum.accounts.vault_rules import (
    VaultRule,
    delete_vault_rule_by,
    list_vault_rules_on,
    set_vault_rule_by,
)
from cerebrum.activity import record_admin_activity
from cerebrum.api.deps import READ_ONLY_TOKEN_REFUSED, get_auth_db, get_caller
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import AccessRole
from cerebrum.vaults import VaultRuntime

router = APIRouter()

NOT_A_PERSON = (
    "Access is managed by a person: from a signed-in session or a token a "
    "person owns, never an agent's"
)
OWNER_REQUIRED = "Only an owner of this vault can change who may use it"
MAINTAINER_REQUIRED = "Only a maintainer of this vault can change its review period"
DIRECTORY_REFUSED = "Only an admin or a vault owner can list accounts"
_VAULT_NOT_FOUND = "Vault not found"
ACCOUNT_NOT_FOUND = "Account not found"


def _refuse_non_person(auth_db: sqlite3.Connection, caller: Caller) -> None:
    """403 for a read-only token and for an agent's token (KTD20). An agent
    is an account that cannot sign in; `require_admin`'s flag does not
    matter here, so an agent given an admin flag is refused too."""
    if caller.read_only:
        raise HTTPException(status_code=403, detail=READ_ONLY_TOKEN_REFUSED)
    if not _can_sign_in(auth_db, int(caller.user_id)):
        raise HTTPException(status_code=403, detail=NOT_A_PERSON)


def _can_sign_in(auth_db: sqlite3.Connection, user_id: int) -> bool:
    # `can_sign_in` asks its caller to hold the lock; see `auth_db.py`.
    with auth_write_lock:
        return can_sign_in(auth_db, user_id)


def _role_in(
    auth_db: sqlite3.Connection, caller: Caller, runtime: VaultRuntime
) -> AccessRole | None:
    """The caller's level in the vault, as a person who manages it. A vault
    served read-only limits what is done to its notes, not who may manage
    its access, so that cap is left out."""
    config = dataclasses.replace(runtime.config, read_only=False)
    return vault_role(auth_db, caller.user_id, config)


def _managed_vault(
    request: Request,
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str,
    need: Literal["maintainer", "owner"],
) -> VaultRuntime:
    """The served vault `vault`, once `caller` is a person with at least
    `need` there. A vault that is not served, or one the caller may not use
    at all, is a 404 -- an account learns no names of vaults it can't use;
    one it may use but not manage is a 403."""
    _refuse_non_person(auth_db, caller)
    runtime: VaultRuntime | None = request.app.state.vaults.get(vault)
    if runtime is not None and (runtime.removed or runtime.reason is not None):
        runtime = None
    role = _role_in(auth_db, caller, runtime) if runtime is not None else None
    if runtime is None or role is None:
        raise HTTPException(status_code=404, detail=_VAULT_NOT_FOUND)
    if not at_least(role, need):
        detail = OWNER_REQUIRED if need == "owner" else MAINTAINER_REQUIRED
        raise HTTPException(status_code=403, detail=detail)
    return runtime


def owned_vault(
    vault: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRuntime:
    """The vault in the path, for an owner of it (or an admin)."""
    return _managed_vault(request, auth_db, caller, vault, "owner")


def maintained_vault(
    vault: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRuntime:
    """The vault in the path, for a maintainer or owner of it (or an admin)."""
    return _managed_vault(request, auth_db, caller, vault, "maintainer")


@router.get("/vaults/{vault}/rules", response_model=list[VaultRule])
def list_rules_route(
    runtime: VaultRuntime = Depends(owned_vault),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[VaultRule]:
    return list_vault_rules_on(auth_db, rule_key(runtime.config), runtime.config.name)


class SetRuleRequest(BaseModel):
    role: AccessRole


def store_rule(
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: tuple[str, str],
    user_id: int,
    role: AccessRole,
) -> VaultRule:
    """Give `user_id` the rule `role` on `vault` -- its name and the key its
    rules are stored under -- as `caller`, and log it: the one place the
    admin's route and the owner's both do it, so both refuse the same
    things (an agent above write, R28; a non-admin lowering the last owner)
    and both name the token the change came from."""
    name, key = vault
    try:
        set_vault_rule_by(auth_db, int(caller.user_id), user_id, key, role)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=ACCOUNT_NOT_FOUND) from exc
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db, caller, "access-rule-set", name, {"account_id": user_id, "role": role}
    )
    return VaultRule(user_id=user_id, vault=name, role=role)


def drop_rule(
    auth_db: sqlite3.Connection, caller: Caller, vault: tuple[str, str], user_id: int
) -> Response:
    """Remove `user_id`'s rule on `vault` (its name and storage key) as
    `caller`, and log it; `store_rule`'s counterpart. A rule that is not
    there is no error."""
    name, key = vault
    try:
        delete_vault_rule_by(auth_db, int(caller.user_id), user_id, key)
    except ForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_admin_activity(
        auth_db, caller, "access-rule-removed", name, {"account_id": user_id}
    )
    return Response(status_code=204)


@router.put("/vaults/{vault}/rules/{user_id}", response_model=VaultRule)
def set_rule_route(
    user_id: int,
    body: SetRuleRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRule:
    """Give an account a rule on this vault: up to `owner` for a person,
    `write` for an agent (R28, enforced where the rule is stored)."""
    vault = (runtime.config.name, rule_key(runtime.config))
    return store_rule(auth_db, caller, vault, user_id, body.role)


@router.delete("/vaults/{vault}/rules/{user_id}", status_code=204)
def delete_rule_route(
    user_id: int,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """Remove an account's rule, so the vault's default applies to it
    again."""
    vault = (runtime.config.name, rule_key(runtime.config))
    return drop_rule(auth_db, caller, vault, user_id)


@router.get("/vaults/{vault}/policy", response_model=VaultPolicy)
def get_policy_route(
    runtime: VaultRuntime = Depends(maintained_vault),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultPolicy:
    """The vault's own settings; a field left `null` follows the instance
    default."""
    return get_vault_policy(auth_db, rule_key(runtime.config))


# What a vault gives accounts without a rule never goes above write (R5).
DefaultAccess = Literal["none", "read", "propose", "write"]


class SetDefaultAccessRequest(BaseModel):
    # Required, so a body that names nothing is refused; `null` goes back
    # to the instance default.
    access_without_rule: DefaultAccess | None


@router.put("/vaults/{vault}/access-default", response_model=VaultPolicy)
def set_default_access_route(
    body: SetDefaultAccessRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultPolicy:
    policy = set_access_without_rule(
        auth_db, rule_key(runtime.config), body.access_without_rule
    )
    record_admin_activity(
        auth_db,
        caller,
        "vault-default-access-set",
        runtime.config.name,
        {"access_without_rule": body.access_without_rule},
    )
    return policy


class SetReviewPeriodRequest(BaseModel):
    # Whole days, at least one; `null` goes back to the instance default.
    review_period_days: Annotated[int, Field(ge=1)] | None


@router.put("/vaults/{vault}/review-period", response_model=VaultPolicy)
def set_review_period_route(
    body: SetReviewPeriodRequest,
    runtime: VaultRuntime = Depends(maintained_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultPolicy:
    policy = set_review_period(
        auth_db, rule_key(runtime.config), body.review_period_days
    )
    record_admin_activity(
        auth_db,
        caller,
        "vault-review-period-set",
        runtime.config.name,
        {"review_period_days": body.review_period_days},
    )
    return policy


@router.get("/account-directory", response_model=list[AccountDirectoryEntry])
def account_directory_route(
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[AccountDirectoryEntry]:
    """The usernames a vault owner picks from when giving access (KTD17):
    for an owner of any vault, and for admins -- nobody else."""
    _refuse_non_person(auth_db, caller)
    owns_one = any(
        at_least(_role_in(auth_db, caller, runtime), "owner")
        for runtime in request.app.state.vaults.values()
        if not runtime.removed and runtime.reason is None
    )
    if not owns_one:
        raise HTTPException(status_code=403, detail=DIRECTORY_REFUSED)
    return list_account_directory(auth_db)
