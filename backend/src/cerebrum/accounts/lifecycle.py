"""What becomes of an account after it was made: a new password through a link
from an admin, reactivating it, and erasing who it was."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import cast

import anyio
from pydantic import BaseModel

from cerebrum.accounts.oidc_accounts import identity_status
from cerebrum.accounts.service import (
    NO_PASSWORD_HASH,
    ForbiddenError,
    InvalidTokenError,
    NotFoundError,
    check_password_length,
    hash_password,
    revoke_sessions,
)
from cerebrum.auth_db import auth_write_lock, hash_token

PASSWORD_RESET_TTL = timedelta(hours=24)

_RESET_REFUSED = "invalid, expired or already used reset link"


class PasswordReset(BaseModel):
    # Shown once: the server keeps a hash of it.
    token: str
    expires_at: datetime


def _account(auth_db: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    """The account, or `NotFoundError`. The caller holds `auth_write_lock`."""
    row = auth_db.execute(
        "SELECT id, username, password_hash, is_active, EXISTS (SELECT 1"
        " FROM erased_accounts WHERE user_id = users.id) AS is_erased"
        " FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"no account {user_id}")
    return cast(sqlite3.Row, row)


def create_password_reset(
    admin_user_id: int, user_id: int, auth_db: sqlite3.Connection
) -> PasswordReset:
    """A link's token that sets a new password for the account, once, within a
    day. It replaces an earlier one. Raises `NotFoundError`, or `ForbiddenError`
    for the admin's own account (whoever holds a stolen session would get past
    the current password), a deactivated one, and one that a password doesn't
    sign in."""
    if admin_user_id == user_id:
        raise ForbiddenError("Change your own password under Account instead")
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC).replace(microsecond=0) + PASSWORD_RESET_TTL
    with auth_write_lock:
        _account(auth_db, user_id)
    if not identity_status(auth_db, user_id).password_usable:
        raise ForbiddenError("This account doesn't sign in with a password")
    with auth_write_lock, auth_db:
        if not _account(auth_db, user_id)["is_active"]:
            raise ForbiddenError("This account is deactivated")
        auth_db.execute(
            "INSERT OR REPLACE INTO password_resets (user_id, token_hash, expires_at)"
            " VALUES (?, ?, ?)",
            (user_id, hash_token(token), expires_at.isoformat()),
        )
    return PasswordReset(token=token, expires_at=expires_at)


async def reset_password(
    token: str, new_password: str, auth_db: sqlite3.Connection
) -> tuple[int, str]:
    """Set the password of the account `token` was made for, and end its
    sessions; its API tokens stay, as with a change of password. Returns its id
    and username. Raises `InvalidTokenError` or `WeakPasswordError`."""
    token_hash = hash_token(token)
    with auth_write_lock:
        _reset_account(auth_db, token_hash)
    check_password_length(new_password)
    password_hash = await anyio.to_thread.run_sync(hash_password, new_password)
    with auth_write_lock, auth_db:
        # Again, as the lock was let go of: it works once.
        account = _reset_account(auth_db, token_hash)
        auth_db.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, account["id"]),
        )
        revoke_sessions(auth_db, account["id"])
    return account["id"], account["username"]


def _reset_account(auth_db: sqlite3.Connection, token_hash: str) -> sqlite3.Row:
    row = auth_db.execute(
        "SELECT users.id, users.username FROM password_resets"
        " JOIN users ON users.id = password_resets.user_id"
        " WHERE token_hash = ? AND expires_at > ? AND users.is_active",
        (token_hash, datetime.now(UTC).isoformat()),
    ).fetchone()
    if row is None:
        raise InvalidTokenError(_RESET_REFUSED)
    return cast(sqlite3.Row, row)


def reactivate_account(user_id: int, auth_db: sqlite3.Connection) -> None:
    """Let a deactivated account in again, with its rules on vaults. Its old
    sessions and API tokens stay revoked. An active one stays as it is."""
    with auth_write_lock, auth_db:
        account = _account(auth_db, user_id)
        if account["is_erased"]:
            raise ForbiddenError("This account was erased")
        if not account["is_active"]:
            # One can have been made while the account was being deactivated.
            revoke_sessions(auth_db, user_id)
        auth_db.execute("UPDATE users SET is_active = 1 WHERE id = ?", (user_id,))


def erase_account(user_id: int, auth_db: sqlite3.Connection) -> None:
    """Forget who a deactivated account was, for good: its username, password,
    link to a provider, groups, rules on vaults and the names of its tokens. The
    row stays under another name, as entries of the activity log, versions of
    notes and proposals name it by number. Raises `ForbiddenError` for an active
    account."""
    with auth_write_lock, auth_db:
        account = _account(auth_db, user_id)
        if account["is_erased"]:
            return
        if account["is_active"]:
            raise ForbiddenError("Deactivate the account before erasing it")
        auth_db.execute(
            "UPDATE users SET username = ?, password_hash = ?, is_admin = 0"
            " WHERE id = ?",
            (_free_name(auth_db, user_id), NO_PASSWORD_HASH, user_id),
        )
        for table in (
            "oidc_identities",
            "group_members",
            "vault_rules",
            "emergency_access",
            "password_resets",
            "refresh_tokens",
        ):
            auth_db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        auth_db.execute(
            "UPDATE api_tokens SET name = 'erased' WHERE user_id = ?", (user_id,)
        )
        now = datetime.now(UTC).isoformat()
        auth_db.execute(
            "UPDATE proposals SET state = 'withdrawn', text = NULL, base_text = NULL,"
            " decided_by = user_id, decided_at = ?"
            " WHERE user_id = ? AND state = 'open'",
            (now, user_id),
        )
        # The names in entries about the account, its tokens and its proposals.
        for names, key, value in (
            ("'$.username', '$.token_name'", "account_id", user_id),
            ("'$.proposed_by'", "proposed_by", account["username"]),
        ):
            auth_db.execute(
                f"UPDATE activity SET detail = json_remove(detail, {names})"
                " WHERE CASE WHEN json_valid(detail)"
                f" THEN json_extract(detail, '$.{key}') END = ?",
                (value,),
            )
        auth_db.execute(
            "INSERT INTO erased_accounts (user_id, erased_at) VALUES (?, ?)",
            (user_id, now),
        )


def _free_name(auth_db: sqlite3.Connection, user_id: int) -> str:
    name = f"erased-{user_id}"
    while auth_db.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
        name += "-"
    return name
