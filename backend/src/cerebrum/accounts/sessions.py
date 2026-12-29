from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

import jwt

from cerebrum.accounts.service import (
    InvalidCredentialError,
    InvalidTokenError,
    TokenReuseDetectedError,
    User,
)
from cerebrum.auth_db import AccountsStore, Connection, hash_token, token_audience
from cerebrum.settings import get_settings


def _mint_access_token(conn: Connection, user_id: int, now: datetime) -> str:
    """Shared by `issue_session()` and `refresh_session()` -- both need
    the exact same "JWT for this user id, expiring at the configured TTL"
    logic, and only the caller's notion of `user_id`/`now` differs.

    Subject is the user id only -- no `is_admin` claim. A later unit's
    `require_admin` does its own fresh DB lookup for authorization,
    deliberately not trusting a JWT claim that can't be invalidated
    before its own expiry.

    The audience is this instance's own (`token_audience`), so another
    Cerebrum's tokens are refused even if it shares `AUTH_JWT_SECRET`.
    """
    settings = get_settings()
    return jwt.encode(
        {
            "sub": str(user_id),
            "aud": token_audience(conn),
            "iat": now,
            "exp": now + timedelta(minutes=settings.auth_access_token_ttl_minutes),
        },
        settings.auth_jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def issue_session(
    user: User, password_hash: str, auth_db: AccountsStore
) -> tuple[str, str]:
    """Mint a new browser session for `user`: a short-lived JWT access
    token plus a DB-backed, single-use-until-rotated opaque refresh token
    (KTD3). Split from `service.py` into its own sibling module -- session
    issuance is its own concern from account creation/authentication,
    mirroring `mcp/notes_tools.py` vs `mcp/graph_tools.py`'s existing
    split-by-sub-domain convention in this codebase.

    Returns `(access_token, refresh_token)`. The refresh token's plaintext
    is returned exactly once, here -- only its SHA-256 hash is ever
    persisted, the same fast-hash-at-rest treatment personal API tokens
    get (KTD4): unlike a password, it's already a high-entropy random
    value, so slow/memory-hard hashing would add latency with no security
    benefit.

    `password_hash` is of the password that was confirmed. Raises
    `InvalidCredentialError` if it was changed since, or the account
    deactivated: that ended every session, so none may start after it.
    """
    with auth_db.writing() as conn:
        is_current = conn.execute(
            "SELECT 1 FROM users WHERE id = %s AND password_hash = %s AND is_active",
            (user.id, password_hash),
        ).fetchone()
        if is_current is None:
            raise InvalidCredentialError("the account changed meanwhile")
        return insert_session(conn, user.id)


def insert_session(conn: Connection, user_id: int) -> tuple[str, str]:
    """`issue_session()`'s work, for a session that has to land in the same
    transaction as other writes: the OpenID Connect callback creates an account,
    links it and signs it in as one unit (`accounts/oidc_accounts.py`).

    Returns `(access_token, refresh_token)`, like `issue_session()`."""
    now = datetime.now(UTC)
    refresh_token = _insert_refresh_token(conn, user_id, secrets.token_hex(16), now)
    return _mint_access_token(conn, user_id, now), refresh_token


def _insert_refresh_token(
    conn: Connection, user_id: int, family_id: str, now: datetime
) -> str:
    """Insert one refresh-token row and return the token's plaintext (only
    its hash is persisted). A new session passes a fresh `family_id`; a
    rotation carries over the `family_id` of the token being rotated,
    which is what makes it a rotation instead of a brand-new login."""
    settings = get_settings()
    refresh_token = secrets.token_urlsafe(32)
    expires_at = now + timedelta(days=settings.auth_refresh_token_ttl_days)
    conn.execute(
        """
        INSERT INTO refresh_tokens (user_id, token_hash, family_id, expires_at)
        VALUES (%s, %s, %s, %s)
        """,
        (user_id, hash_token(refresh_token), family_id, expires_at),
    )
    return refresh_token


def forget_expired_sessions(auth_db: AccountsStore) -> None:
    """Drop the refresh tokens that expired: each refresh leaves one."""
    with auth_db.writing(however_long=True) as conn:
        conn.execute(
            "DELETE FROM refresh_tokens WHERE expires_at < %s", (datetime.now(UTC),)
        )


def refresh_session(refresh_token: str, auth_db: AccountsStore) -> tuple[str, str]:
    """Rotate a refresh token: consume `refresh_token`, mint and persist
    its replacement (same `family_id`, new value), and issue a fresh JWT
    access token for the token's owner.

    Rotation is one atomic conditional `UPDATE`, not a read-then-write --
    two threads racing the same `refresh_token` must not both observe it
    as valid and each mint an independent replacement (a real sibling-token
    fork, indistinguishable from theft after the fact). Only one `UPDATE`
    can flip a given row's `revoked_at` from NULL, so at most one caller
    ever proceeds to rotation; the other lands in the reuse-detection path
    below in the same call, not a later one.

    Raises `InvalidTokenError` if `refresh_token` is unknown or expired,
    or `TokenReuseDetectedError` if it was already rotated/consumed by an
    earlier call -- in the latter case, every other still-valid token in
    the same `family_id` is revoked too (KTD3's theft response: reusing a
    rotated-away token means *some* holder of that family is an attacker,
    so the whole lineage is burned rather than guessing which branch was
    legitimate).
    """
    now = datetime.now(UTC)
    token_hash = hash_token(refresh_token)

    # One block spans the UPDATE attempt and, when it misses, the follow-up
    # SELECT/UPDATE that distinguishes reuse from an unknown/expired token, so
    # nothing comes between them.
    #
    # Deliberately never `raise` inside it: that would undo what it wrote, so
    # the reuse branch's family-revocation `UPDATE` records its outcome
    # in a local flag and raises only after the block has exited (and
    # committed) normally.
    reuse_detected = False
    with auth_db.writing() as conn:
        # RETURNING avoids a separate follow-up SELECT for the row this
        # same statement just updated -- both the update and the read of
        # its result happen in one round trip against the connection.
        rotate_cursor = conn.execute(
            """
            UPDATE refresh_tokens SET revoked_at = %s
            WHERE token_hash = %s AND revoked_at IS NULL AND expires_at > %s
            RETURNING user_id, family_id
            """,
            (now, token_hash, now),
        )
        owner_row = rotate_cursor.fetchone()

        if owner_row is not None:
            new_refresh_token = _insert_refresh_token(
                conn, owner_row["user_id"], owner_row["family_id"], now
            )
            return (
                _mint_access_token(conn, owner_row["user_id"], now),
                new_refresh_token,
            )

        # The atomic UPDATE didn't touch a row -- either this token_hash
        # doesn't exist, is expired, or was already rotated away. One more
        # SELECT (no WHERE on revoked_at/expires_at) tells which.
        existing_row = conn.execute(
            "SELECT family_id, revoked_at FROM refresh_tokens WHERE token_hash = %s",
            (token_hash,),
        ).fetchone()

        if existing_row is not None and existing_row["revoked_at"] is not None:
            # Already consumed by an earlier rotation -- this presentation
            # is a reuse of a dead token. Burn the whole family: every
            # token descended from the same original login, not just this
            # one.
            conn.execute(
                """
                UPDATE refresh_tokens SET revoked_at = %s
                WHERE family_id = %s AND revoked_at IS NULL
                """,
                (now, existing_row["family_id"]),
            )
            reuse_detected = True

    if reuse_detected:
        raise TokenReuseDetectedError("refresh token already used")

    raise InvalidTokenError("unknown or expired refresh token")


def end_session(refresh_token: str, auth_db: AccountsStore) -> None:
    """Revokes every token of `refresh_token`'s family, the session a login
    started. A token already rotated away counts too: the browser may log out
    with one while a refresh is in flight. An unknown token changes nothing."""
    with auth_db.writing() as conn:
        conn.execute(
            """
            UPDATE refresh_tokens SET revoked_at = %s
            WHERE revoked_at IS NULL AND family_id = (
                SELECT family_id FROM refresh_tokens WHERE token_hash = %s
            )
            """,
            (datetime.now(UTC), hash_token(refresh_token)),
        )
