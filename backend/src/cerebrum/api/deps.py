from __future__ import annotations

import ipaddress
import logging
import sqlite3
from datetime import datetime
from typing import cast

from fastapi import Depends, HTTPException, Query, Request
from fastapi.dependencies.models import Dependant
from fastapi.exceptions import RequestValidationError

from cerebrum.accounts.service import can_sign_in
from cerebrum.accounts.throttle import Origin
from cerebrum.api.errors import Refusal
from cerebrum.auth import (
    AuthenticationError,
    Caller,
    TokenRefusedError,
    verify_credential,
)
from cerebrum.auth_db import auth_write_lock
from cerebrum.index.scope import NoteScope
from cerebrum.read_only import VaultFolderMissingError, VaultReadOnlyError
from cerebrum.vaults import (
    AccessNeeded,
    VaultAccess,
    VaultFailedToStartError,
    VaultNotFoundError,
    VaultRuntime,
    access_vault,
    check_writable,
)

logger = logging.getLogger(__name__)

# Those the log has named already; few, as each is a private address.
_undeclared_proxies: set[str] = set()


def get_scope(
    folder: str = Query("", description="Only this folder, subfolders included."),
    changed_since: datetime | None = Query(
        None,
        description=(
            "Only notes whose file is dated at this time or later, such as "
            "`2026-12-01T08:00:00Z`; UTC when it has no offset. Not for "
            "keeping a copy in step: it can't show deletions, and a file "
            "restored or synced with an older date doesn't count."
        ),
    ),
) -> NoteScope:
    """The filters of the routes that list or search notes."""
    return NoteScope(folder, changed_since)


def get_auth_db(request: Request) -> sqlite3.Connection:
    return cast(sqlite3.Connection, request.app.state.auth_db)


def request_scheme(request: Request) -> str:
    """The scheme the browser used to reach Cerebrum, for a sign-in
    provider's redirect URI and the cookies' `Secure` flag (KTD4). Read from the raw
    `X-Forwarded-Proto` header nginx sets, falling back to the socket's own
    scheme: uvicorn doesn't trust forwarded headers from nginx, so behind
    it `request.url.scheme` is always `http`."""
    forwarded = request.headers.get("x-forwarded-proto", "")
    scheme = forwarded.split(",")[0].strip().lower()
    return scheme if scheme in ("http", "https") else request.url.scheme


def sign_in_origin(request: Request) -> Origin:
    """Where a sign-in came from. Its address is shared when a proxy sent it
    that `CEREBRUM_TRUSTED_PROXIES` doesn't name: it says whose request it is in
    `X-Forwarded-For`, and nginx saw nothing but the proxy. Only at a private
    address, where such a proxy is, so that nobody on the internet gets rid of
    the wait by sending the header."""
    peer = request.headers.get("x-real-ip") or _peer(request)
    is_shared = (
        "x-forwarded-for" in request.headers
        # What nginx saw before it believed a trusted proxy.
        and request.headers.get("x-cerebrum-peer", peer) == peer
        and _is_private(peer)
    )
    if is_shared and peer not in _undeclared_proxies:
        _undeclared_proxies.add(peer)
        logger.warning(
            "A proxy at %s is in front of Cerebrum, and everyone behind it counts "
            "as one address. Set CEREBRUM_TRUSTED_PROXIES=%s to tell them apart",
            peer,
            peer,
        )
    return Origin(client_address(request), is_shared)


def _peer(request: Request) -> str:
    return request.client.host if request.client else ""


def _is_private(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_private
    except ValueError:
        return False


def client_address(request: Request) -> str:
    """Where a request came from, to count wrong passwords by. Whoever holds an
    IPv6 address holds the 64 bits after its network's, so those count as
    one."""
    address = device_address(request)
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is None:
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return address


def device_address(request: Request) -> str:
    """The address nginx saw (`X-Real-IP`, which it always sets itself), or the
    socket's without nginx."""
    peer = _peer(request)
    address = request.headers.get("x-real-ip") or peer
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return peer
    return address


def bearer_credential(request: Request) -> str | None:
    """The token in an `Authorization: Bearer <token>` header, if any."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header.removeprefix("Bearer ")
    return None


# What a read-only token is told when it reaches anything but a read of
# notes (R8).
READ_ONLY_TOKEN_REFUSED = "This token is read-only: it can only read notes"
# What a token for certain vaults is told outside them.
SCOPED_TOKEN_REFUSED = (
    "This token is for the notes of certain vaults: it can't manage tokens, "
    "accounts, vaults or settings"
)


async def get_caller(
    request: Request,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Caller:
    """Who the request is made as (`verify_credential`'s `Caller`), or 401.
    `api_router`'s default dependencies (see `router.py`) run it, so every
    REST route included into that router requires it to succeed. FastAPI
    caches it within a request, so the credential is verified once
    however many dependencies ask for it. Reads only
    the `Authorization: Bearer <token>` header, never a cookie: the
    refresh-token cookie is a structurally separate credential that
    `accounts/sessions.py`'s `refresh_session()` reads directly, never
    through this dependency (see `api/auth.py`'s `unauthenticated_router`,
    which is mounted outside `api_router` precisely so it never picks up
    this dependency).
    """
    try:
        return await verify_credential(bearer_credential(request), auth_db)
    except TokenRefusedError as exc:
        # An expired token, or an agent's whose responsible person is gone.
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail="Not authenticated") from exc


# Routes that only read, and take what to read in a body; as their own router
# names them.
_READS_BY_POST = frozenset({"/recall"})


async def refuse_read_only_writes(
    request: Request, caller: Caller = Depends(get_caller)
) -> None:
    """403 for a read-only token on any method but GET (and HEAD, a GET
    without its body) (KTD4). Another of `api_router`'s default
    dependencies, so every route that can change something -- a note, a
    token, an account, a route added later -- refuses a read-only token
    before its own dependencies run. The exceptions are `_READS_BY_POST`."""
    if (
        caller.read_only
        and request.method not in ("GET", "HEAD")
        and request.scope["route"].path not in _READS_BY_POST
    ):
        raise Refusal(403, READ_ONLY_TOKEN_REFUSED, "token_limited")


def refuse_notes_only(caller: Caller) -> None:
    """403 for a token that is only for notes (`Caller.notes_only`)."""
    if caller.notes_only:
        reason = READ_ONLY_TOKEN_REFUSED if caller.read_only else SCOPED_TOKEN_REFUSED
        raise Refusal(403, reason, "token_limited")


def refuse_expiring(request: Request, caller: Caller = Depends(get_caller)) -> None:
    """403 for a token that ends one day, on whatever would change tokens,
    accounts, access or settings: a token, an account or an access rule it
    made would outlive it. It may read them. `require_admin` and
    `refuse_non_person` ask too, so a route added later is covered."""
    if caller.expires and request.method not in ("GET", "HEAD"):
        raise Refusal(
            403,
            "A token with an end date can't change tokens, accounts, access "
            "or settings; sign in for that",
            "token_limited",
        )


async def require_full_caller(caller: Caller = Depends(get_caller)) -> str:
    """The calling account's id, or 403 for a token that is only for notes
    (KTD4): for the routes such a token may not even read, such as the
    caller's own tokens and account, whatever the method."""
    refuse_notes_only(caller)
    return caller.user_id


def require_admin(
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> str:
    """Layers on top of `get_caller` (which already ran and
    proved the caller is a currently-active account) to additionally
    require `is_admin`. Routes that depend on this end up doubly gated:
    `api_router`'s default `Depends(get_caller)` runs first as always,
    then this dependency's own `Depends(get_caller)` resolves to the same
    cached result within the request and layers the admin check on top.

    A token that is only for notes is refused here whatever its account
    (KTD4), so no admin route, of any method and including one added later,
    is open to an admin's read-only token or one for certain vaults. One with
    an end date may only read (`refuse_expiring`).

    Always a fresh `SELECT` against `is_admin`, never a JWT claim --
    `accounts/sessions.py`'s `_mint_access_token()` deliberately excludes
    one (see its docstring, KTD3): a claim baked into the token at login
    time couldn't be revoked before the token's own expiry if an admin
    were later demoted, whereas this lookup reflects the current row on
    every call.

    A missing row (the caller's account was deleted out from under an
    otherwise-valid token -- not expected in practice, since
    `get_caller` already confirmed the account exists and is
    active moments ago, but not impossible under a race) is treated the
    same as "not admin": 403, not a 500. There's nothing actionable a
    caller could do differently for "doesn't exist" vs. "exists but isn't
    admin" here, and a 500 would leak that distinction for no benefit.
    """
    refuse_notes_only(caller)
    refuse_expiring(request, caller)
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring: an unlocked read can race a concurrent
    # thread's locked write against this same shared connection.
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT is_admin FROM users WHERE id = ?", (caller.user_id,)
        ).fetchone()

    if row is None or not row["is_admin"]:
        raise Refusal(403, "Admin privileges required", "admins_only")

    return caller.user_id


# What an agent's token is told when it reaches a route a person answers for.
NOT_A_PERSON = (
    "Access is managed by a person: from a signed-in session or a token a "
    "person owns, never an agent's"
)


def refuse_non_person(
    request: Request, auth_db: sqlite3.Connection, caller: Caller
) -> None:
    """403 for a token only for notes and for an agent's token (KTD20). An agent
    is an account that cannot sign in; `require_admin`'s flag does not
    matter here, so an agent given an admin flag is refused too. Routes that
    change policy or preferences run it before their own permission check."""
    refuse_notes_only(caller)
    refuse_expiring(request, caller)
    # `can_sign_in` asks its caller to hold the lock; see `auth_db.py`.
    with auth_write_lock:
        person = can_sign_in(auth_db, int(caller.user_id))
    if not person:
        raise Refusal(403, NOT_A_PERSON, "people_only")


def require_person(
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> None:
    """`refuse_non_person` as a route dependency. List it before
    `require_admin` so an agent with an admin flag is refused first."""
    refuse_non_person(request, auth_db, caller)


def vault_path_parameter(vault: str) -> None:
    """Declares the `{vault}` segment of the `/v/{vault}` routes, so the
    schema shows it as a path parameter. `router.py` attaches it to that
    copy of the vault-scoped routes only; `get_vault_access` reads the
    segment itself."""
    del vault


def get_vault_access(
    request: Request,
    caller: Caller = Depends(get_caller),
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
            caller,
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
    """Refuse a write that needs write access (a move, a task change, an
    upload) to a caller who may only read or propose, or to an extra
    vault whose folder is missing or whose index failed to start.
    Attached as a route-level dependency, which runs before the handler
    reads the request body -- so an upload is refused without being
    received. See `_check_write` for the statuses."""
    _check_write(access, "write")


def require_proposable_vault(access: VaultAccess = Depends(get_vault_access)) -> None:
    """The same for a create, edit or delete, which a caller with propose
    access is let through on: the handler branches on `access.role` and,
    below write, proposes the change (`proposals.py`)."""
    _check_write(access, "propose")


def _check_write(access: VaultAccess, need: AccessNeeded) -> None:
    """403, like `require_admin`: a policy refusal the frontend shows
    verbatim, not a missing route (405) or a session problem (401). A
    missing folder is a 503, like the health check for a missing main
    vault: the server can't serve this write right now, and it works
    again once the folder is back. A vault that failed to start is a 503
    too, with a message of its own pointing to the server log: the folder
    is there, so the folder-missing text would send the user looking in
    the wrong place."""
    try:
        check_writable(access, need)
    except VaultReadOnlyError as exc:
        # Raised also where only this account can't write.
        for_all = access.runtime.config.read_only
        code = "vault_read_only" if for_all else "more_access_needed"
        raise Refusal(403, str(exc), code) from exc
    except (VaultFolderMissingError, VaultFailedToStartError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _query_names(dependant: Dependant) -> set[str]:
    names = {field.alias for field in dependant.query_params}
    return names.union(*(_query_names(inner) for inner in dependant.dependencies))


def refuse_unknown_query(request: Request) -> None:
    """Answers 422, naming the parameter, to a query parameter the route
    doesn't take: `?limit=5` where there is no limit would otherwise look
    obeyed. What a route takes is read from its declaration, the parameters
    of its dependencies included, so none has to be listed twice.
    Not seen: a parameter of a dependency given to `include_router`, and the
    fields of a `Query()` model. No route it guards has either.

    `vault` on a bare vault route stays ignored: only the `/v/{vault}` path
    picks a vault (SPEC.md)."""
    known = _query_names(request.scope["route"].dependant)
    if "vault" not in request.path_params:
        known.add("vault")
    unknown = [name for name in request.query_params if name not in known]
    if unknown:
        raise RequestValidationError(
            [
                {
                    "type": "extra_forbidden",
                    "loc": ("query", name),
                    "msg": f"Unknown query parameter '{name}'",
                    "input": request.query_params[name],
                }
                for name in unknown
            ]
        )
