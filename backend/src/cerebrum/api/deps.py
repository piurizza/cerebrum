from __future__ import annotations

import sqlite3
from typing import cast

from fastapi import Depends, HTTPException, Request

from cerebrum.auth import AuthenticationError, verify_credential
from cerebrum.auth_db import auth_write_lock
from cerebrum.read_only import VaultFolderMissingError, VaultReadOnlyError
from cerebrum.vaults import (
    VaultAccess,
    VaultFailedToStartError,
    VaultNotFoundError,
    VaultRuntime,
    access_vault,
    check_writable,
)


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
    caller may use it (`access_vault`, which asks `vault_role`, the one
    access rule). `router.py` runs it for every vault-scoped route, so a
    route that never asks for its vault is still access-checked.

    `router.py` includes the vault-scoped routes twice: under
    `/v/{vault}`, where the path segment names the vault, and bare, which
    always means the main vault. The name is read from the path only,
    never from a query parameter: a `?vault=` on a bare route is ignored,
    so each vault has one address (the one the frontend's offline cache
    cleanup knows about).

    An unknown vault and one the caller may not use give the same 404,
    so an account learns no names of vaults it can't use."""
    try:
        return access_vault(
            request.app.state,
            auth_db,
            identity,
            request.path_params.get("vault"),
            "read",
        )
    except VaultNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Vault not found") from exc


def get_vault(access: VaultAccess = Depends(get_vault_access)) -> VaultRuntime:
    """The addressed vault's runtime: its folder and settings (`config`)
    and its index connection (`conn`)."""
    return access.runtime


def require_writable_vault(access: VaultAccess = Depends(get_vault_access)) -> None:
    """Refuse a write `check_writable` refuses: to a vault the caller may
    only read, or to an extra vault whose folder is missing or whose index
    failed to start. Attached as a
    route-level dependency, which runs before the handler reads the
    request body -- so an upload is refused without being received.

    403, like `require_admin`: a policy refusal the frontend shows
    verbatim, not a missing route (405) or a session problem (401). A
    missing folder is a 503, like the health check for a missing main
    vault: the server can't serve this write right now, and it works
    again once the folder is back. A vault that failed to start is a 503
    too, with a message of its own pointing to the server log: the folder
    is there, so the folder-missing text would send the user looking in
    the wrong place."""
    try:
        check_writable(access)
    except VaultReadOnlyError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (VaultFolderMissingError, VaultFailedToStartError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
