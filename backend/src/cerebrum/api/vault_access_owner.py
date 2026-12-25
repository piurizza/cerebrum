"""Who may use a vault, set by the vault's own people (R25, R26, R30,
KTD17, KTD18, KTD20): its rules and default access by an owner, its review
period by a maintainer, each for that vault only. An admin counts as owner
of every vault, so these routes also serve them.

An access change is made by a person -- from a signed-in session or a
person's API token, the token named in the activity log -- never by an
agent's token, even one that carries an admin flag, and never by a
read-only token."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from cerebrum.accounts.directory import AccountDirectoryEntry, list_account_directory
from cerebrum.accounts.emergency import (
    MOST_HOURS,
    EmergencyAccess,
    end_emergency_access,
    recent_emergency_access,
    take_emergency_access,
)
from cerebrum.accounts.groups import (
    GroupName,
    GroupRule,
    delete_group_rule,
    list_group_rules,
    set_group_rule,
)
from cerebrum.accounts.service import (
    ForbiddenError,
    NoEffectError,
    NotFoundError,
)
from cerebrum.accounts.vault_access import (
    admins_use_every_vault,
    at_least,
    main_access_lock,
    rule_key,
)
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
from cerebrum.activity import record_activity, record_admin_activity, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    refuse_non_person,
    require_admin,
)
from cerebrum.api.errors import Refusal
from cerebrum.api.setting_fields import locked_message
from cerebrum.auth import Caller
from cerebrum.read_log import forget_reads, set_logs_reads
from cerebrum.settings import (
    AccessRole,
    DefaultAccessRole,
    GroupAccessRole,
    get_settings,
)
from cerebrum.vaults import VaultRuntime, management_role

router = APIRouter()

OWNER_REQUIRED = "Only an owner of this vault can change who may use it"
MAINTAINER_REQUIRED = "Only a maintainer of this vault can change its review period"
DIRECTORY_REFUSED = "Only an admin or a vault owner can list accounts"
_VAULT_NOT_FOUND = "Vault not found"
ACCOUNT_NOT_FOUND = "Account not found"


def _role_in(
    auth_db: sqlite3.Connection, caller: Caller, runtime: VaultRuntime
) -> AccessRole | None:
    """The caller's level in the vault, as a person who manages it. A vault
    served read-only limits what is done to its notes, not who may manage
    its access, so that cap is left out."""
    return management_role(auth_db, caller.user_id, runtime)


def managed_vault(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    request: Request,
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str,
    need: Literal["maintainer", "owner"],
    refusal: str | None = None,
) -> VaultRuntime:
    """The served vault `vault`, once `caller` is a person with at least
    `need` there. A vault that is not served, or one the caller may not use
    at all, is a 404 -- an account learns no names of vaults it can't use;
    one it may use but not manage is a 403, worded `refusal` (by default the
    access routes' own text)."""
    refuse_non_person(request, auth_db, caller)
    runtime: VaultRuntime | None = request.app.state.vaults.get(vault)
    if runtime is not None and (runtime.removed or runtime.reason is not None):
        runtime = None
    role = _role_in(auth_db, caller, runtime) if runtime is not None else None
    if runtime is None or role is None:
        raise Refusal(404, _VAULT_NOT_FOUND, "vault_not_found")
    if not at_least(role, need):
        detail = refusal or (OWNER_REQUIRED if need == "owner" else MAINTAINER_REQUIRED)
        raise Refusal(403, detail, "more_access_needed")
    return runtime


def owned_vault(
    vault: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRuntime:
    """The vault in the path, for an owner of it (or an admin)."""
    return managed_vault(request, auth_db, caller, vault, "owner")


def maintained_vault(
    vault: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRuntime:
    """The vault in the path, for a maintainer or owner of it (or an admin)."""
    return managed_vault(request, auth_db, caller, vault, "maintainer")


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
    things (a rule on an admin; an agent above write, R28; a non-admin
    lowering the last owner) and both name the token the change came from."""
    name, key = vault
    try:
        set_vault_rule_by(auth_db, int(caller.user_id), user_id, key, role)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=ACCOUNT_NOT_FOUND) from exc
    except NoEffectError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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


class SetGroupRuleRequest(BaseModel):
    group: GroupName
    role: GroupAccessRole


@router.get("/vaults/{vault}/group-rules", response_model=list[GroupRule])
def list_group_rules_route(
    runtime: VaultRuntime = Depends(owned_vault),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[GroupRule]:
    """What the identity provider's groups give on this vault. `members` is how
    many accounts are known to be in the group."""
    return list_group_rules(auth_db, rule_key(runtime.config))


@router.put("/vaults/{vault}/group-rules", response_model=list[GroupRule])
def set_group_rule_route(
    body: SetGroupRuleRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[GroupRule]:
    """Give everyone in a group of the identity provider a level on this vault,
    and answer with the vault's group rules. The group's name is in the body,
    as it may hold a slash."""
    key = rule_key(runtime.config)
    set_group_rule(auth_db, key, body.group, body.role)
    record_admin_activity(
        auth_db,
        caller,
        "group-rule-set",
        runtime.config.name,
        {"group": body.group, "role": body.role},
    )
    return list_group_rules(auth_db, key)


@router.delete("/vaults/{vault}/group-rules", status_code=204)
def delete_group_rule_route(
    group: str,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """Remove the rule of `group`. One that is not there is no error."""
    if delete_group_rule(auth_db, rule_key(runtime.config), group):
        record_admin_activity(
            auth_db,
            caller,
            "group-rule-removed",
            runtime.config.name,
            {"group": group},
        )
    return Response(status_code=204)


class EmergencyAccessRequest(BaseModel):
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    hours: int = Field(1, ge=1, le=MOST_HOURS)


@router.get("/vaults/{vault}/emergency-access", response_model=list[EmergencyAccess])
def list_emergency_access_route(
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[EmergencyAccess]:
    """The admins who read this vault without a rule, now or in the last 30 days,
    and why."""
    return recent_emergency_access(auth_db, caller, rule_key(runtime.config))


@router.post("/vaults/{vault}/emergency-access", response_model=list[EmergencyAccess])
def take_emergency_access_route(
    body: EmergencyAccessRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[EmergencyAccess]:
    """Read this vault for some hours without a rule, as an admin. Its owners see
    who does and why, and it is always in the activity log. 409 where admins use
    every vault anyway."""
    if admins_use_every_vault():
        raise HTTPException(status_code=409, detail="Admins can use every vault here")
    name, key = runtime.config.name, rule_key(runtime.config)
    take_emergency_access(auth_db, caller, name, key, body.reason, body.hours)
    return recent_emergency_access(auth_db, caller, key)


@router.delete("/vaults/{vault}/emergency-access/{user_id}", status_code=204)
def end_emergency_access_route(
    user_id: int,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """End it before its time, as that admin or an owner of the vault."""
    name, key = runtime.config.name, rule_key(runtime.config)
    end_emergency_access(auth_db, caller, name, key, user_id)
    return Response(status_code=204)


class SetReadLogRequest(BaseModel):
    logs_reads: bool


@router.put("/vaults/{vault}/read-log", status_code=204)
def set_read_log_route(
    body: SetReadLogRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """Log who reads which note of this vault, or stop. Only an admin may, as
    whoever runs the server answers for watching the people who use it. The
    change itself is always in the activity log."""
    name = runtime.config.name
    if set_logs_reads(auth_db, rule_key(runtime.config), body.logs_reads):
        forget_reads()
        record_activity(
            auth_db,
            caller,
            rest_channel(caller),
            name,
            "read-log-set",
            detail={"logs_reads": body.logs_reads},
            always=True,
        )
    return Response(status_code=204)


class EffectiveVaultPolicy(VaultPolicy):
    """A vault's policy as the app shows it. For the main vault, a non-blank
    `CEREBRUM_MAIN_VAULT_ACCESS` locks the default access (KTD6): then
    `access_without_rule` is the variable's value, `locked` is true,
    `env_var` names it and `shadowed` is what an owner stored in the app,
    which applies if the variable is removed (`null` when nothing is
    stored). Otherwise `locked` is false and the other two are `null`."""

    locked: bool
    env_var: str | None
    shadowed: DefaultAccessRole | None


def _locking_variable(runtime: VaultRuntime) -> str | None:
    """The variable that locks this vault's default access, if any: only the
    main vault has one."""
    return main_access_lock() if runtime.config.is_default else None


def effective_policy(
    auth_db: sqlite3.Connection, runtime: VaultRuntime
) -> EffectiveVaultPolicy:
    """The vault's stored policy with the main-vault lock laid over it."""
    stored = get_vault_policy(auth_db, rule_key(runtime.config))
    variable = _locking_variable(runtime)
    if variable is None:
        return EffectiveVaultPolicy(
            **stored.model_dump(), locked=False, env_var=None, shadowed=None
        )
    return EffectiveVaultPolicy(
        access_without_rule=get_settings().cerebrum_main_vault_access,
        review_period_days=stored.review_period_days,
        locked=True,
        env_var=variable,
        shadowed=stored.access_without_rule,
    )


@router.get("/vaults/{vault}/policy", response_model=EffectiveVaultPolicy)
def get_policy_route(
    runtime: VaultRuntime = Depends(maintained_vault),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> EffectiveVaultPolicy:
    """The vault's own settings; a field left `null` follows the instance
    default."""
    return effective_policy(auth_db, runtime)


class SetDefaultAccessRequest(BaseModel):
    # Required, so a body that names nothing is refused; `null` goes back
    # to the instance default.
    access_without_rule: DefaultAccessRole | None


@router.put("/vaults/{vault}/access-default", response_model=EffectiveVaultPolicy)
def set_default_access_route(
    body: SetDefaultAccessRequest,
    runtime: VaultRuntime = Depends(owned_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> EffectiveVaultPolicy:
    """Set the default access. An admin counts as an owner, so this is the
    one route both Access panels use. A variable that sets the main vault's
    default refuses a value (409); `null` still clears the value stored
    under it."""
    variable = _locking_variable(runtime)
    if variable is not None and body.access_without_rule is not None:
        raise Refusal(
            409, locked_message("the default access", variable), "set_by_environment"
        )
    set_access_without_rule(auth_db, rule_key(runtime.config), body.access_without_rule)
    record_admin_activity(
        auth_db,
        caller,
        "vault-default-access-set",
        runtime.config.name,
        {"access_without_rule": body.access_without_rule},
    )
    return effective_policy(auth_db, runtime)


class SetReviewPeriodRequest(BaseModel):
    # Whole days, at least one; `null` goes back to the instance default.
    review_period_days: Annotated[int, Field(ge=1)] | None


@router.put("/vaults/{vault}/review-period", response_model=EffectiveVaultPolicy)
def set_review_period_route(
    body: SetReviewPeriodRequest,
    runtime: VaultRuntime = Depends(maintained_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> EffectiveVaultPolicy:
    set_review_period(auth_db, rule_key(runtime.config), body.review_period_days)
    record_admin_activity(
        auth_db,
        caller,
        "vault-review-period-set",
        runtime.config.name,
        {"review_period_days": body.review_period_days},
    )
    return effective_policy(auth_db, runtime)


@router.get("/account-directory", response_model=list[AccountDirectoryEntry])
def account_directory_route(
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[AccountDirectoryEntry]:
    """The usernames a vault owner picks from when giving access (KTD17):
    for an owner of any vault, and for admins -- nobody else."""
    refuse_non_person(request, auth_db, caller)
    owns_one = any(
        at_least(_role_in(auth_db, caller, runtime), "owner")
        for runtime in request.app.state.vaults.values()
        if not runtime.removed and runtime.reason is None
    )
    if not owns_one:
        raise HTTPException(status_code=403, detail=DIRECTORY_REFUSED)
    return list_account_directory(auth_db)
