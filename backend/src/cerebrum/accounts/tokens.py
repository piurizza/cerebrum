from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from pydantic import BaseModel

from cerebrum.accounts.service import NotFoundError, can_sign_in
from cerebrum.accounts.vault_access import name_of_key
from cerebrum.auth_db import auth_write_lock, hash_token

# Cosmetic only, for log/identification purposes (e.g. spotting a leaked
# token shape in a log line) -- NOT a security boundary. The token's
# entropy comes entirely from the `secrets.token_urlsafe(32)` suffix; the
# prefix is hashed along with the rest of the string below, same as every
# other character.
_TOKEN_PREFIX = "cbm_pat_"

# Put in front of `_TOKEN_PREFIX` on a token that relies on a limit v0.6.0
# does not know (KTD17): `ro_` on a read-only token, `ag_` on a full token
# for an account that cannot sign in (an agent account, which v0.6.0 would
# give the main vault whatever its rules say). Such a token is stored under
# `api_token_hash()`'s scoped form, which v0.6.0's plain `hash_token()`
# lookup never matches -- so a downgrade refuses these tokens instead of
# widening them.
_READ_ONLY_PREFIX = "ro_"
_AGENT_PREFIX = "ag_"
# A token with an end date or for certain vaults, read-only or not: limits
# v0.8.0 doesn't know. It hashes this prefix the plain way, so it refuses the
# token too.
_LIMITED_PREFIX = "li_"
_SCOPED_PREFIXES = (_READ_ONLY_PREFIX, _AGENT_PREFIX, _LIMITED_PREFIX)


@dataclass(frozen=True)
class TokenLimits:
    """What a token may not do that its account may."""

    # It may only read notes (R8).
    read_only: bool = False
    # When it stops working; `None` is never.
    expires_at: datetime | None = None
    # The only vaults it reaches, by `vaults.id`; `None` is all.
    vaults: tuple[int, ...] | None = None


NO_LIMITS = TokenLimits()


def has_expired(expires_at: str | None, now: datetime) -> bool:
    return expires_at is not None and datetime.fromisoformat(expires_at) <= now


class ApiTokenMeta(BaseModel):
    """Token metadata safe to hand back to a caller -- deliberately never
    includes the plaintext token or its hash. `create_api_token()` returns
    the plaintext exactly once, separately from this model."""

    id: int
    name: str
    created_at: str
    last_used_at: str | None
    revoked: bool
    # True for a token that may only read notes (R8).
    read_only: bool
    # The admin who minted the token for this account (KTD7), or None when
    # the account's owner made it.
    created_by: int | None
    # When it stops working, or None for never.
    expires_at: str | None
    expired: bool
    # The only vaults it reaches, by name, or None for every vault of its
    # account. A vault that is gone is left out.
    vaults: list[str] | None


def api_token_hash(token: str) -> str:
    """What `api_tokens.token_hash` holds for `token`: the plain
    `hash_token()`, or for a token that relies on a newer limit (its
    `ro_` or `ag_` prefix) the hash of `scoped:` + the token, which an
    older version looking the token up by its plain hash never finds
    (KTD17). Minting and verifying both call this, so the prefix alone
    picks the form."""
    if token.startswith(_SCOPED_PREFIXES):
        return hash_token(f"scoped:{token}")
    return hash_token(token)


class AgentTokenRefusedError(Exception):
    """An agent account asked to mint itself a token. Only an admin mints
    an agent's tokens (`POST /api/accounts/{id}/tokens`): otherwise one
    leaked agent token could mint copies that survive revoking it."""


def create_api_token(
    user_id: int,
    name: str,
    auth_db: sqlite3.Connection,
    limits: TokenLimits = NO_LIMITS,
) -> tuple[str, ApiTokenMeta]:
    """Generate a new personal API token for `user_id`, persist only its
    SHA-256 hash, and return `(plaintext_token, metadata)` -- the owner's
    own token, in one locked transaction (`insert_api_token`).

    An account that cannot sign in (an agent) is refused
    (`AgentTokenRefusedError`).

    SHA-256, not Argon2: unlike a password, this is already a high-entropy
    random value (`secrets.token_urlsafe(32)`), so slow/memory-hard
    hashing would only add latency with no security benefit -- the same
    rationale `accounts/sessions.py`'s refresh-token hashing documents
    (KTD4).

    Returns the metadata alongside the plaintext (rather than the bare
    `str` an earlier sketch of this function's signature had) because the
    caller (the `POST /tokens` endpoint) needs `id`/`created_at`/etc. for
    its 201 response body, and every value needed to build that metadata
    is already local to this function (the row it just inserted) -- a
    second round-trip back to the DB just to re-read what was just written
    would be redundant.
    """
    with auth_write_lock, auth_db:
        if not can_sign_in(auth_db, user_id):
            raise AgentTokenRefusedError
        return insert_api_token(auth_db, user_id, name, limits)


def insert_api_token(
    auth_db: sqlite3.Connection,
    user_id: int,
    name: str,
    limits: TokenLimits,
    *,
    created_by: int | None = None,
) -> tuple[str, ApiTokenMeta]:
    """Mint a token for `user_id` and return `(plaintext_token, metadata)`,
    inside the caller's transaction: the caller holds `auth_write_lock`, so
    an admin route can check the account and mint in one locked block.
    `created_by` is the admin minting it for another account (KTD7).

    A token with limits, and one for an account that cannot sign in, get a
    prefix of their own (KTD17); the account is checked in the same
    transaction as the insert.
    """
    secret = f"{_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    created_at = datetime.now(UTC).isoformat()
    if limits.expires_at is not None or limits.vaults is not None:
        token = f"{_LIMITED_PREFIX}{secret}"
    elif limits.read_only:
        token = f"{_READ_ONLY_PREFIX}{secret}"
    elif not can_sign_in(auth_db, user_id):
        token = f"{_AGENT_PREFIX}{secret}"
    else:
        token = secret
    expires_at = limits.expires_at.isoformat() if limits.expires_at else None
    vaults = None if limits.vaults is None else json.dumps(limits.vaults)
    cursor = auth_db.execute(
        """
        INSERT INTO api_tokens
            (user_id, name, token_hash, created_at, read_only, created_by,
             expires_at, vaults)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            name,
            api_token_hash(token),
            created_at,
            int(limits.read_only),
            created_by,
            expires_at,
            vaults,
        ),
    )
    meta = ApiTokenMeta(
        id=cast(int, cursor.lastrowid),
        name=name,
        created_at=created_at,
        last_used_at=None,
        revoked=False,
        read_only=limits.read_only,
        created_by=created_by,
        expires_at=expires_at,
        expired=False,
        vaults=_vault_names(auth_db, vaults),
    )
    return token, meta


def _vault_names(auth_db: sqlite3.Connection, vaults: str | None) -> list[str] | None:
    """The names of a token's vaults (its `vaults` column). The caller holds
    `auth_write_lock`."""
    if vaults is None:
        return None
    rows = auth_db.execute(
        "SELECT key FROM vaults WHERE removed_at IS NULL"
        " AND id IN (SELECT value FROM json_each(?)) ORDER BY key",
        (vaults,),
    ).fetchall()
    return [name_of_key(row["key"]) for row in rows]


def list_api_tokens(user_id: int, auth_db: sqlite3.Connection) -> list[ApiTokenMeta]:
    """Metadata only, for every token belonging to `user_id`, newest first."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring: an unlocked read can race a concurrent
    # thread's locked write against this same shared connection.
    now = datetime.now(UTC)
    with auth_write_lock:
        rows = auth_db.execute(
            """
            SELECT id, name, created_at, last_used_at, revoked_at, read_only,
                created_by, expires_at, vaults
            FROM api_tokens
            WHERE user_id = ?
            ORDER BY created_at DESC
            """,
            (user_id,),
        ).fetchall()
        return [
            ApiTokenMeta(
                id=row["id"],
                name=row["name"],
                created_at=row["created_at"],
                last_used_at=row["last_used_at"],
                revoked=row["revoked_at"] is not None,
                read_only=bool(row["read_only"]),
                created_by=row["created_by"],
                expires_at=row["expires_at"],
                expired=has_expired(row["expires_at"], now),
                vaults=_vault_names(auth_db, row["vaults"]),
            )
            for row in rows
        ]


def revoke_api_token(user_id: int, token_id: int, auth_db: sqlite3.Connection) -> None:
    """Revoke `token_id`, scoped to tokens owned by `user_id`.

    `WHERE id = ? AND user_id = ?` means a caller can never affect a token
    that isn't their own no matter what id they pass -- and a rowcount of 0
    is deliberately indistinguishable between "no such token" and "exists,
    but belongs to someone else": both raise `NotFoundError`, so the
    caller can't use this endpoint to probe which token ids exist.
    """
    with auth_write_lock, auth_db:
        cursor = auth_db.execute(
            """
            UPDATE api_tokens SET revoked_at = ?
            WHERE id = ? AND user_id = ? AND revoked_at IS NULL
            """,
            (datetime.now(UTC).isoformat(), token_id, user_id),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"no api token {token_id} for this account")
