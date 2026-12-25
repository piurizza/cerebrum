from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from cerebrum.accounts.tokens import api_token_hash, has_expired
from cerebrum.auth_db import auth_write_lock, token_audience
from cerebrum.settings import get_settings

# `_verify_api_token()` records `last_used_at` on every successful use, but
# not on every single request -- a token used every few seconds (e.g. an
# MCP client polling) doesn't need a fresh fsync'd write each time just to
# advance a display-only timestamp by a few seconds. Skipping the write
# when the existing value is already this recent keeps the metadata
# "recently used" accurate to well within human-observable granularity
# while cutting per-request write/lock volume for frequent callers.
_LAST_USED_AT_UPDATE_INTERVAL = timedelta(minutes=1)


@dataclass(frozen=True)
class Caller:
    """Who a verified credential speaks for (KTD3): the account, the
    personal API token used (`None` for a browser session), and that token's
    limits: whether it may only read notes (R8), the only vaults it reaches
    (`vaults.id`; `None` is every vault of the account), and whether it ends
    one day. A session has none of them."""

    user_id: str
    token_id: int | None = None
    read_only: bool = False
    vaults: frozenset[int] | None = None
    expires: bool = False

    @property
    def notes_only(self) -> bool:
        """Whether the token is for notes, and never for tokens, accounts and
        settings: those would let it past its own limits."""
        return self.read_only or self.vaults is not None


class AuthenticationError(Exception):
    """Raised by `verify_credential()` when a credential fails verification."""


class TokenRefusedError(AuthenticationError):
    """A token that is or was valid is refused for a reason the caller may
    know: whoever holds the token learns nothing about anyone else's."""


# What an expired token's holder is told.
TOKEN_EXPIRED = "This token expired; make a new one in Cerebrum's settings"


class ResponsiblePersonError(TokenRefusedError):
    """An agent's token was refused because the agent has no active
    responsible person (R27, KTD8): theirs was deactivated, or it never had
    one. Unlike the plain `AuthenticationError`, its message says why and is
    meant for the caller -- the token itself was valid, so the reason leaks
    nothing -- so an admin knows to name a new person."""


# What a refused agent is told (R27). Names the way out.
RESPONSIBLE_PERSON_INACTIVE = (
    "This agent's responsible person is deactivated, so the agent is "
    "stopped: an admin must assign it a new responsible person"
)
RESPONSIBLE_PERSON_MISSING = (
    "This agent has no responsible person, so the agent is stopped: "
    "an admin must assign it one"
)


class NotASessionError(Exception):
    """Raised by `verify_session_credential()` for a credential that
    verifies, but as a personal API token rather than a browser session's
    access token."""


async def verify_session_credential(
    credential: str | None, auth_db: sqlite3.Connection
) -> str:
    """`verify_credential()`, accepting only a browser session's access
    token, for the few actions a personal API token must never take --
    linking a sign-in provider, which would turn a leaked API token into a
    lasting login (KTD5).

    Raises `AuthenticationError` for a credential that doesn't verify at
    all, and `NotASessionError` for a valid personal API token, so the
    caller can answer 401 and 403 respectively."""
    if not credential:
        raise AuthenticationError("no credential presented")
    try:
        return await _verify_access_token(credential, auth_db)
    except jwt.PyJWTError:
        pass
    _verify_api_token(credential, auth_db)
    raise NotASessionError("a personal API token, not a session")


async def verify_credential(
    credential: str | None, auth_db: sqlite3.Connection
) -> Caller:
    """Verify a bearer-token-style credential and return the `Caller` it
    authenticates, or raise `AuthenticationError`.

    This is a backend-wide function (KTD4/KTD10), not MCP-scoped --
    positioned beside `api/deps.py` so REST routes can eventually depend
    on the exact same function rather than accumulating a second,
    divergent auth path. Async, since real credential verification needs
    to check state (here, a fresh `users.is_active` lookup) rather than
    pure computation.

    U3 (first real slice, KTD10): validates a session access token -- a
    JWT signed with `auth_jwt_secret`, HS256, subject = user id (see
    `accounts/sessions.py`'s `issue_session()`). Signature/expiry alone
    isn't enough: a signed JWT stays valid until its own TTL regardless of
    server-side state, so a deactivated account's still-unexpired token
    would otherwise keep authenticating for up to `auth_access_token_ttl_minutes`.
    The extra `users.is_active` lookup below closes that gap on every call
    rather than merely bounding it to the TTL window.

    U6: personal API tokens are the second credential shape this function
    verifies. A credential that fails JWT decoding (`except
    jwt.PyJWTError` below) is not immediately rejected -- it falls through
    to `_verify_api_token()`, an opaque-token hash lookup against
    `api_tokens` (see `accounts/tokens.py`'s `create_api_token()` for how
    those are minted). JWT decode failure is the right signal to try this
    second path on: a personal API token (`cbm_pat_...`, from
    `secrets.token_urlsafe`) is never valid base64url-JWT-with-dots shape
    by construction, so there's no ambiguity about which branch a given
    credential belongs to.

    Design note on the `auth_db` parameter (added in U3): this function
    previously took only `credential`, when it was a fixed-sentinel stub
    with no state to check. Real verification needs a live connection, so
    an explicit `auth_db: sqlite3.Connection` parameter was added -- the
    same explicit-connection-argument convention every other DB-touching
    function in this codebase already follows (`register_account()`,
    `authenticate()`, `issue_session()`), rather than reaching for a
    module-level global or a request-scoped contextvar this codebase has
    no other precedent for. The one existing call site, `mcp/auth.py`'s
    `SharedFunctionTokenVerifier`, is updated to supply it via the same
    `app.state.auth_db` REST routes already reach through `api/deps.py`'s
    `get_auth_db()` -- see `mcp/context.py`'s new `get_auth_db(app)` and
    `mcp/auth.py`'s updated constructor. The REST-side
    `get_caller(request)` dependency (`api/deps.py`) supplies this
    the same way, via `Depends(get_auth_db)`.
    """
    if not credential:
        raise AuthenticationError("no credential presented")

    try:
        return Caller(user_id=await _verify_access_token(credential, auth_db))
    except jwt.PyJWTError:
        # Not a valid/current/correctly-signed access-token JWT -- fall
        # through to the personal-API-token path instead of rejecting
        # outright (see this function's docstring). `_verify_api_token()`
        # raises its own `AuthenticationError` on failure, so nothing more
        # is needed in this branch.
        return _verify_api_token(credential, auth_db)


async def _verify_access_token(credential: str, auth_db: sqlite3.Connection) -> str:
    """The session-access-token half of `verify_credential()`. Raises
    `jwt.PyJWTError` for anything that isn't a valid access-token JWT (so
    the caller can try it as a personal API token), and
    `AuthenticationError` for a valid one whose account is gone or
    inactive."""
    settings = get_settings()
    with auth_write_lock:
        audience = token_audience(auth_db)
    # Expiry, audience and issue time are all required: a token without an
    # expiry would never expire, and one without this instance's audience
    # was issued by another Cerebrum.
    payload = jwt.decode(
        credential,
        settings.auth_jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        audience=audience,
        options={"require": ["exp", "iat", "sub", "aud"]},
    )

    user_id = payload.get("sub")
    # Locked even though it's a single read: sqlite3's Connection object is
    # not safe for concurrent statement execution from multiple threads --
    # see `auth_db.py`'s `auth_write_lock` docstring and
    # `accounts/service.py`'s `_is_first_account` for where this was
    # actually reproduced (a raw `sqlite3.InterfaceError`, not a clean
    # application-level exception).
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT is_active FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    if row is None or not row["is_active"]:
        raise AuthenticationError("invalid credential")

    return str(user_id)


def _verify_api_token(credential: str, auth_db: sqlite3.Connection) -> Caller:
    """The personal-API-token half of `verify_credential()` (U6): hash
    `credential` and look it up against `api_tokens`, joined to `users` so
    a deactivated account's tokens stop working immediately (R4). A token
    past its `expires_at` is refused with a `TokenRefusedError`; without one
    it lasts until it is revoked.

    Two separate locked sections, not one: checking validity and recording
    `last_used_at` have no atomicity requirement between them (unlike
    `accounts/sessions.py`'s refresh-token rotation, which genuinely needs
    one atomic statement to prevent a fork) -- a `last_used_at` update
    that's a few requests stale under concurrent use is harmless. The
    write itself is skipped entirely when the existing value is already
    within `_LAST_USED_AT_UPDATE_INTERVAL`, so a token used every few
    seconds (e.g. a polling MCP client) doesn't pay a fresh fsync'd write
    on every single request just to advance a display-only timestamp.

    The hash form follows the token's prefix (`api_token_hash()`, KTD17);
    its limits come from its row, on every request.

    An agent account (kind `agent`) is refused with a
    `ResponsiblePersonError` when its responsible person is deactivated or
    missing (R27, KTD8). This is the one place that checks, so REST, MCP
    and any later credential path inherit it.
    """
    token_hash = api_token_hash(credential)
    with auth_write_lock:
        row = auth_db.execute(
            """
            SELECT api_tokens.id AS token_id, api_tokens.user_id AS user_id,
                   api_tokens.last_used_at AS last_used_at,
                   api_tokens.read_only AS read_only,
                   api_tokens.expires_at AS expires_at,
                   api_tokens.vaults AS vaults,
                   users.is_active AS is_active,
                   users.responsible_user_id AS responsible_user_id,
                   responsible.is_active AS responsible_is_active,
                   users.kind = 'agent' AS is_agent
            FROM api_tokens
            JOIN users ON users.id = api_tokens.user_id
            LEFT JOIN users AS responsible
                ON responsible.id = users.responsible_user_id
            WHERE api_tokens.token_hash = ? AND api_tokens.revoked_at IS NULL
            """,
            (token_hash,),
        ).fetchone()

    if row is None or not row["is_active"]:
        raise AuthenticationError("invalid credential")
    if row["is_agent"]:
        # An agent works only while a person answers for it (R27, KTD8).
        if row["responsible_user_id"] is None:
            raise ResponsiblePersonError(RESPONSIBLE_PERSON_MISSING)
        if not row["responsible_is_active"]:
            raise ResponsiblePersonError(RESPONSIBLE_PERSON_INACTIVE)

    now = datetime.now(UTC)
    if has_expired(row["expires_at"], now):
        raise TokenRefusedError(TOKEN_EXPIRED)
    last_used_at = row["last_used_at"]
    stale = (
        last_used_at is None
        or now - datetime.fromisoformat(last_used_at) >= _LAST_USED_AT_UPDATE_INTERVAL
    )
    if stale:
        with auth_write_lock, auth_db:
            auth_db.execute(
                "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                (now.isoformat(), row["token_id"]),
            )

    return Caller(
        user_id=str(row["user_id"]),
        token_id=int(row["token_id"]),
        read_only=bool(row["read_only"]),
        vaults=None if row["vaults"] is None else frozenset(json.loads(row["vaults"])),
        expires=row["expires_at"] is not None,
    )
