from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import cast

from fastapi import Depends, HTTPException, Request

from cerebrum.accounts.vault_access import VaultRole, vault_role
from cerebrum.auth import AuthenticationError, verify_credential
from cerebrum.auth_db import auth_write_lock
from cerebrum.read_only import VAULT_FOLDER_MISSING
from cerebrum.vaults import VaultRuntime


def get_auth_db(request: Request) -> sqlite3.Connection:
    return cast(sqlite3.Connection, request.app.state.auth_db)


def bearer_credential(request: Request) -> str | None:
    """The token in an `Authorization: Bearer <token>` header, if any."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header.removeprefix("Bearer ")
    return None


async def get_current_identity(
    request: Request,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> str:
    """`api_router`'s default dependency (see `router.py`) -- every REST
    route included into that router requires this to succeed. Reads only
    the `Authorization: Bearer <token>` header, never a cookie: the
    refresh-token cookie is a structurally separate credential that
    `accounts/sessions.py`'s `refresh_session()` reads directly, never
    through this dependency (see `api/auth.py`'s `unauthenticated_router`,
    which is mounted outside `api_router` precisely so it never picks up
    this dependency).
    """
    try:
        return await verify_credential(bearer_credential(request), auth_db)
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail="Not authenticated") from exc


def require_admin(
    identity: str = Depends(get_current_identity),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> str:
    """Layers on top of `get_current_identity` (which already ran and
    proved `identity` is a currently-active account) to additionally
    require `is_admin`. Routes that depend on this end up doubly gated:
    `api_router`'s default `Depends(get_current_identity)` runs first as
    always, then this dependency's own `Depends(get_current_identity)`
    resolves to the same cached result within the request and layers the
    admin check on top.

    Always a fresh `SELECT` against `is_admin`, never a JWT claim --
    `accounts/sessions.py`'s `_mint_access_token()` deliberately excludes
    one (see its docstring, KTD3): a claim baked into the token at login
    time couldn't be revoked before the token's own expiry if an admin
    were later demoted, whereas this lookup reflects the current row on
    every call.

    A missing row (the identity's account was deleted out from under an
    otherwise-valid token -- not expected in practice, since
    `get_current_identity` already confirmed the account exists and is
    active moments ago, but not impossible under a race) is treated the
    same as "not admin": 403, not a 500. There's nothing actionable a
    caller could do differently for "doesn't exist" vs. "exists but isn't
    admin" here, and a 500 would leak that distinction for no benefit.
    """
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring: an unlocked read can race a concurrent
    # thread's locked write against this same shared connection.
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT is_admin FROM users WHERE id = ?", (identity,)
        ).fetchone()

    if row is None or not row["is_admin"]:
        raise HTTPException(status_code=403, detail="Admin privileges required")

    return identity


@dataclass(frozen=True)
class VaultAccess:
    """The vault a request addresses, and what the caller may do there."""

    runtime: VaultRuntime
    role: VaultRole


def vault_path_parameter(vault: str) -> None:
    """Declares the `{vault}` segment of the `/v/{vault}` routes, so the
    schema shows it as a path parameter. `router.py` attaches it to that
    copy of the vault-scoped routes only; `get_vault_access` reads the
    segment itself."""
    del vault


def get_vault_access(
    request: Request,
    identity: str = Depends(get_current_identity),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultAccess:
    """Resolve the vault a vault-scoped route addresses and check the
    caller may use it (`vault_role`, the one access rule).

    `router.py` includes the vault-scoped routes twice: under
    `/v/{vault}`, where the path segment names the vault, and bare, which
    always means the main vault. The name is read from the path only,
    never from a query parameter: a `?vault=` on a bare route is ignored,
    so each vault has one address (the one the frontend's offline cache
    cleanup knows about).

    An unknown vault and one the caller may not use give the same 404,
    so an account learns no names of vaults it can't use."""
    vaults: dict[str, VaultRuntime] = request.app.state.vaults
    name = request.path_params.get("vault") or request.app.state.default_vault
    runtime = vaults.get(name)
    role = vault_role(auth_db, identity, runtime.config) if runtime else None
    if runtime is None or role is None:
        raise HTTPException(status_code=404, detail="Vault not found")
    return VaultAccess(runtime=runtime, role=role)


def get_vault(access: VaultAccess = Depends(get_vault_access)) -> VaultRuntime:
    """The addressed vault's runtime: its folder and settings (`config`)
    and its index connection (`conn`)."""
    return access.runtime


def require_writable_vault(access: VaultAccess = Depends(get_vault_access)) -> None:
    """Refuse a write to a vault the caller may only read -- a read-only
    vault -- or whose folder is missing. Attached as a route-level
    dependency, which runs before the handler reads the request body -- so
    an upload is refused without being received.

    403, like `require_admin`: a policy refusal the frontend shows
    verbatim, not a missing route (405) or a session problem (401). A
    vault whose folder is missing refuses every write too, with a 503."""
    if access.role != "write":
        raise HTTPException(status_code=403, detail="This vault is read-only")
    # 503, like the health check for a missing main vault: the server
    # can't serve this write right now, and it works again once the folder
    # is back. Never created here -- see `main.py`'s `_prepare_vault_folder`.
    if not access.runtime.config.root.is_dir():
        raise HTTPException(status_code=503, detail=VAULT_FOLDER_MISSING)
