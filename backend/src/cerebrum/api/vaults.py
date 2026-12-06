from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from cerebrum.accounts.vault_access import VaultRole, vault_role
from cerebrum.api.deps import get_auth_db, get_current_identity
from cerebrum.settings import LinkFormat
from cerebrum.vaults import VaultRuntime

router = APIRouter()


class VaultInfo(BaseModel):
    name: str
    # The main vault, served on the bare `/api/...` paths too.
    is_default: bool
    # True when the caller may only read this vault.
    read_only: bool
    # What the caller may do in this vault (`vault_role`): `write` or
    # `read`, the same answer as `read_only`, spelled as the access rule
    # gives it.
    role: VaultRole
    link_format: LinkFormat
    # False when the vault's folder is missing (or not a folder), or it
    # failed to start: it shows nothing and refuses writes (the health
    # check answers `degraded`). The main vault's write recreates its
    # missing folder instead.
    ok: bool


@router.get("/vaults", response_model=list[VaultInfo])
def list_vaults(
    request: Request,
    identity: str = Depends(get_current_identity),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[VaultInfo]:
    """The vaults the caller may use, the main vault first. Vaults the
    caller may not use are left out, so their names never reach it."""
    return vaults_for(auth_db, identity, request.app.state.vaults)


def vaults_for(
    auth_db: sqlite3.Connection, user_id: str, vaults: dict[str, VaultRuntime]
) -> list[VaultInfo]:
    """The vaults in `vaults` the account `user_id` may use, in order,
    as `GET /api/vaults` and MCP's `list-vaults` both report them."""
    listed = []
    for runtime in vaults.values():
        role = vault_role(auth_db, user_id, runtime.config)
        if role is None:
            continue
        listed.append(
            VaultInfo(
                name=runtime.config.name,
                is_default=runtime.config.is_default,
                read_only=role != "write",
                role=role,
                link_format=runtime.config.link_format,
                ok=runtime.ok,
            )
        )
    return listed
