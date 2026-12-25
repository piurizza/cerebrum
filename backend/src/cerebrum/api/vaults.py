from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from cerebrum.accounts.service import can_sign_in
from cerebrum.accounts.vault_access import admins_use_every_vault, at_least, rule_key
from cerebrum.accounts.vault_rules import set_vault_rule_locked
from cerebrum.activity import record_admin_activity
from cerebrum.api.deps import get_auth_db, get_caller, require_admin
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.history.recorder import history_of
from cerebrum.index.problems import count_note_problems
from cerebrum.proposals import count_open
from cerebrum.read_log import logs_reads
from cerebrum.runtime_vaults import (
    RemovedVault,
    RuntimeVaultError,
    create_vault,
    list_removed,
    remove_vault,
    restore_vault,
)
from cerebrum.settings import AccessRole, LinkFormat
from cerebrum.vaults import (
    VaultRuntime,
    VaultSource,
    VaultStatus,
    caller_role,
    management_role,
)

router = APIRouter()


class VaultInfo(BaseModel):
    name: str
    # The main vault, served on the bare `/api/...` paths too.
    is_default: bool
    # True when the caller may only read this vault: below `propose`.
    read_only: bool
    # What the caller may do in this vault (`vault_role`, capped for a
    # read-only token): its level on the ladder, `read`, `propose`,
    # `write`, `maintainer` or `owner`. `none` is only listed with `all`.
    role: AccessRole
    # What the caller may do about this vault's access, whatever `role`
    # says: `owner` or `maintainer` for a person who manages it (an admin is
    # an owner everywhere), `null` for anyone else, an agent and a read-only
    # token included. `role` is capped at `read` on a read-only vault; this
    # is not, because that cap limits notes, not who manages access.
    manages: Literal["maintainer", "owner"] | None = None
    link_format: LinkFormat
    # How many notes need repair, such as broken frontmatter: see
    # `GET /api/note-problems`.
    note_problems: int = 0
    # Changes that wait to be accepted: everyone's for a caller who may write,
    # otherwise its own (`GET /api/proposals`).
    open_proposals: int = 0
    # Whether older versions of its notes are kept.
    history: bool = False
    # Whether the activity log says who read which note here: for everyone who
    # may read it to know.
    logs_reads: bool = False
    # False when the vault's folder is missing (or not a folder), or it
    # failed to start: it shows nothing and refuses writes (the health
    # check answers `degraded`). The main vault's write recreates its
    # missing folder instead.
    ok: bool
    # `indexing` while a vault created in the app builds its first index
    # (`ok` stays true then, and writes are accepted); `unavailable` is
    # `ok: false`; `ready` otherwise.
    status: VaultStatus
    # `env` for the main vault and `CEREBRUM_VAULTS`, `runtime` for a vault
    # an admin created in the app.
    source: VaultSource
    # Why an `unavailable` vault is, for an admin caller only: it names
    # server paths, so a member never sees it.
    unavailable_reason: str | None = None


@router.get("/vaults", response_model=list[VaultInfo])
def list_vaults(
    request: Request,
    every: bool = Query(
        False,
        alias="all",
        description="For an admin: also the vaults it manages but may not read, "
        "with the role `none`.",
    ),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[VaultInfo]:
    """The vaults the caller may use, the main vault first. Vaults the
    caller may not use are left out, so their names never reach it."""
    return vaults_for(auth_db, caller, request.app.state.vaults, every=every)


def vaults_for(
    auth_db: sqlite3.Connection,
    caller: Caller,
    vaults: dict[str, VaultRuntime],
    *,
    every: bool = False,
) -> list[VaultInfo]:
    """The vaults in `vaults` `caller` may use, in order, as
    `GET /api/vaults` and MCP's `list-vaults` both report them -- each
    with the role `caller_role` gives, so a read-only token sees `read`
    everywhere."""
    listed = []
    waiting = count_open(auth_db, int(caller.user_id))
    admin = _is_admin(auth_db, caller)
    # An agent, or a token only for notes, never manages access (KTD20).
    person = not caller.notes_only and _can_sign_in(auth_db, int(caller.user_id))
    for runtime in vaults.values():
        if runtime.removed:
            continue
        role: AccessRole = caller_role(auth_db, caller, runtime) or "none"
        if role == "none" and not (every and admin and not caller.notes_only):
            continue
        managed = management_role(auth_db, caller.user_id, runtime) if person else None
        everyones, own = waiting.get(rule_key(runtime.config), (0, 0))
        listed.append(
            VaultInfo(
                name=runtime.config.name,
                is_default=runtime.config.is_default,
                read_only=not at_least(role, "propose"),
                role=role,
                manages=managed if managed in ("maintainer", "owner") else None,
                link_format=runtime.config.link_format,
                note_problems=(
                    count_note_problems(runtime.conn) if runtime.available else 0
                ),
                open_proposals=everyones if at_least(role, "write") else own,
                history=history_of(runtime.config.root) is not None,
                logs_reads=logs_reads(auth_db, rule_key(runtime.config)),
                ok=runtime.ok,
                status=runtime.status,
                source=runtime.source,
                unavailable_reason=runtime.unavailable_reason if admin else None,
            )
        )
    return listed


def _can_sign_in(auth_db: sqlite3.Connection, user_id: int) -> bool:
    # `can_sign_in` asks its caller to hold the lock; see `auth_db.py`.
    with auth_write_lock:
        return can_sign_in(auth_db, user_id)


def _is_admin(auth_db: sqlite3.Connection, caller: Caller) -> bool:
    """Whether `caller` is an admin and not a token only for notes, the two
    things `require_admin` checks."""
    if caller.notes_only:
        return False
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT is_admin FROM users WHERE id = ?", (caller.user_id,)
        ).fetchone()
    return row is not None and bool(row["is_admin"])


# Vaults created, removed and restored while the server runs (U10). Each
# route is admin-only, which also refuses a read-only token.


class CreateVaultRequest(BaseModel):
    name: str


class CreatedVault(BaseModel):
    vault: VaultInfo
    # True when the folder already existed and was taken over as it was;
    # false when it was created empty.
    adopted: bool


def _refusal(exc: RuntimeVaultError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


def _created(
    auth_db: sqlite3.Connection, caller: Caller, runtime: VaultRuntime, adopted: bool
) -> CreatedVault:
    listed = vaults_for(auth_db, caller, {runtime.config.name: runtime}, every=True)
    return CreatedVault(vault=listed[0], adopted=adopted)


@router.post("/vaults", response_model=CreatedVault, status_code=201)
async def create_vault_route(
    body: CreateVaultRequest,
    request: Request,
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreatedVault:
    """Create the vault `name` in `CEREBRUM_VAULTS_DIR`, adopting a folder
    that is already there. It lists as `indexing` at once."""
    try:
        runtime, adopted = await create_vault(request.app, auth_db, caller, body.name)
    except RuntimeVaultError as exc:
        raise _refusal(exc) from exc
    if not admins_use_every_vault() and _can_sign_in(auth_db, int(caller.user_id)):
        # Or nobody could use it until another admin gave somebody a rule.
        with auth_write_lock, auth_db:
            set_vault_rule_locked(
                auth_db, int(caller.user_id), rule_key(runtime.config), "owner"
            )
    record_admin_activity(
        auth_db,
        caller,
        "vault-created",
        vault=body.name,
        detail={"name": body.name, "adopted": adopted},
    )
    return _created(auth_db, caller, runtime, adopted)


@router.get("/vaults/removed", response_model=list[RemovedVault])
def list_removed_vaults(
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[RemovedVault]:
    """Removed runtime vaults, which an admin can restore."""
    return list_removed(auth_db)


@router.delete("/vaults/{name}", status_code=204)
async def remove_vault_route(
    name: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    """Remove a vault created in the app: access ends, the folder and the
    vault's rules stay, and the name stays taken until it is restored."""
    try:
        await remove_vault(request.app, auth_db, name)
    except RuntimeVaultError as exc:
        raise _refusal(exc) from exc
    record_admin_activity(
        auth_db, caller, "vault-removed", vault=name, detail={"name": name}
    )
    return Response(status_code=204)


@router.post("/vaults/{name}/restore", response_model=CreatedVault)
async def restore_vault_route(
    name: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> CreatedVault:
    """Restore a removed vault with its folder and the access it had."""
    try:
        runtime, adopted = await restore_vault(request.app, auth_db, name)
    except RuntimeVaultError as exc:
        raise _refusal(exc) from exc
    record_admin_activity(
        auth_db,
        caller,
        "vault-restored",
        vault=name,
        detail={"name": name, "adopted": adopted},
    )
    return _created(auth_db, caller, runtime, adopted)
