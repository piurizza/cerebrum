from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from pydantic import BaseModel

from cerebrum.accounts.service import (
    NO_PASSWORD_HASH,
    ForbiddenError,
    NotFoundError,
    UsernameTakenError,
    can_sign_in,
    has_password,
    other_admin_has_password,
)
from cerebrum.accounts.tokens import ApiTokenMeta, insert_api_token, list_api_tokens
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.accounts.vault_rules import set_vault_rule_locked
from cerebrum.auth_db import auth_write_lock, hash_token
from cerebrum.settings import AccessRole

# How long an admin-generated invite stays redeemable. A few days is
# generous enough for the invited person to actually receive and act on
# it (this is a self-hosted, small-household deployment -- R8 -- not a
# same-second automated flow) while still bounding a leaked-but-unused
# invite's window of usefulness. Module-level constant, mirroring
# `service.py`'s `_FAILED_LOGIN_LOCKOUT_THRESHOLD`/`_LOCKOUT_DURATION`,
# rather than a magic literal inline below.
INVITE_TTL = timedelta(days=7)


class AccountSummary(BaseModel):
    """Account metadata safe to hand back to an admin caller -- mirrors
    `accounts/tokens.py`'s `ApiTokenMeta` pattern: deliberately excludes
    the password hash and any other sensitive column, exposing only what
    an admin needs to decide which account to deactivate."""

    id: int
    username: str
    is_admin: bool
    is_active: bool
    # False for an agent account: no password and no identity linked at a
    # sign-in provider, so it is reached through its tokens only (KTD6).
    can_sign_in: bool
    # The person answerable for an agent account (R9); None for a person.
    responsible_user_id: int | None = None


# What an admin is told when minting a token for an account that can sign
# in: a credential that acts as a person is theirs to make (KTD7).
AGENT_TOKENS_ONLY = (
    "Tokens can be minted for agent accounts only; "
    "a person creates their own in Settings"
)


# What an admin is told when handing over something that is not an agent, or
# to an account that cannot answer for one (R9).
NOT_AN_AGENT = "Only an agent account has a responsible person"
AGENT_NOT_RESPONSIBLE = "An agent cannot be responsible for an agent: choose a person"


def list_accounts(auth_db: sqlite3.Connection) -> list[AccountSummary]:
    """Every account in the system, for the admin-only account list that
    backs the "which account do I deactivate" UI -- there was previously
    no way for an admin to discover account ids at all short of reading
    the DB directly."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring: an unlocked read can race a concurrent
    # thread's locked write against this same shared connection.
    with auth_write_lock:
        # `can_sign_in` is `service.can_sign_in()`'s test, for every row.
        rows = auth_db.execute(
            """
            SELECT id, username, is_admin, is_active, responsible_user_id,
                password_hash != ? OR EXISTS (
                    SELECT 1 FROM oidc_identities WHERE user_id = users.id
                ) AS can_sign_in
            FROM users ORDER BY id
            """,
            (NO_PASSWORD_HASH,),
        ).fetchall()

    return [
        AccountSummary(
            id=row["id"],
            username=row["username"],
            is_admin=bool(row["is_admin"]),
            is_active=bool(row["is_active"]),
            can_sign_in=bool(row["can_sign_in"]),
            responsible_user_id=row["responsible_user_id"],
        )
        for row in rows
    ]


def create_invite(admin_user_id: int, auth_db: sqlite3.Connection) -> str:
    """Generate a new invite, persist only its SHA-256 hash, and return the
    plaintext token exactly once -- same shape as `tokens.py`'s
    `create_api_token()`: the plaintext is never recoverable from the DB
    after this call returns.
    """
    token = secrets.token_urlsafe(32)
    token_hash = hash_token(token)
    now = datetime.now(UTC)
    expires_at = now + INVITE_TTL

    # Single-row insert, still taken under `auth_write_lock` per this
    # codebase's established idiom for every write against `auth_db` (see
    # `auth_db.py`'s `auth_write_lock` docstring), not just multi-statement
    # ones.
    with auth_write_lock, auth_db:
        auth_db.execute(
            """
            INSERT INTO invites (token_hash, created_by, expires_at)
            VALUES (?, ?, ?)
            """,
            (token_hash, admin_user_id, expires_at.isoformat()),
        )

    return token


def deactivate_account(
    admin_user_id: int, target_user_id: int, auth_db: sqlite3.Connection
) -> None:
    """Deactivate `target_user_id` and immediately, atomically revoke every
    credential that account could otherwise keep using: its refresh-token
    sessions AND its personal API tokens.

    The self-deactivation check runs first and needs no DB access at all
    -- it's a plain id comparison -- so it's deliberately outside (before)
    the locked block below: raising `ForbiddenError` here can never leave
    partial state, unlike a failure mid-cascade would.

    The three UPDATEs that follow run inside exactly one
    `with auth_write_lock, auth_db:` block, not three separate locked
    calls, so a failure between any of them rolls the whole sequence back
    together -- an account can never end up inactive with a still-valid
    session or API token, or vice versa (deactivated in the users table
    but a mid-cascade crash leaves a token un-revoked).

    A nonexistent `target_user_id` is treated as a no-op, not an error:
    all three UPDATEs simply affect 0 rows. This is an admin-only,
    idempotent operation ("make sure this account is deactivated") where
    calling it twice, or against an id that's already gone, isn't a
    meaningfully different admin mistake from calling it once -- unlike
    `revoke_api_token()`'s `NotFoundError`, there's no per-caller
    ownership scoping here for a 404 to usefully disambiguate ("not yours"
    vs. "doesn't exist"), so the extra rowcount check isn't worth the
    complexity it would add.
    """
    if admin_user_id == target_user_id:
        raise ForbiddenError("an admin cannot deactivate their own account")

    now = datetime.now(UTC).isoformat()
    with auth_write_lock, auth_db:
        target = auth_db.execute(
            "SELECT is_admin, is_active, password_hash FROM users WHERE id = ?",
            (target_user_id,),
        ).fetchone()
        if (
            target is not None
            and target["is_admin"]
            and target["is_active"]
            and has_password(target["password_hash"])
            and not other_admin_has_password(auth_db, target_user_id)
        ):
            # Raised before any write, so the rollback leaves nothing behind.
            raise ForbiddenError(
                "cannot deactivate the last admin who can sign in with a password"
            )
        auth_db.execute(
            "UPDATE users SET is_active = 0 WHERE id = ?", (target_user_id,)
        )
        auth_db.execute(
            """
            UPDATE refresh_tokens SET revoked_at = ?
            WHERE user_id = ? AND revoked_at IS NULL
            """,
            (now, target_user_id),
        )
        auth_db.execute(
            """
            UPDATE api_tokens SET revoked_at = ?
            WHERE user_id = ? AND revoked_at IS NULL
            """,
            (now, target_user_id),
        )


@dataclass(frozen=True)
class NewAgent:
    """What an admin chooses for a new agent account."""

    username: str
    # The name of its first token.
    token_name: str
    # Whether that token may only read notes (R8).
    read_only: bool
    # The `rule_key` of the one vault it is made for, and its role there.
    vault_key: str
    role: AccessRole


def create_agent_account(
    admin_user_id: int, agent: NewAgent, auth_db: sqlite3.Connection
) -> tuple[AccountSummary, str, ApiTokenMeta]:
    """Create an agent account -- one that cannot sign in (KTD6) -- with
    its rule on one vault and its first token, and return the account and
    the token's plaintext and metadata. The plaintext is never recoverable
    after this.

    Unless `agent.vault_key` is the main vault's,
    the agent also gets a `none` rule on the main vault, so it reaches the
    one vault it was made for whatever `CEREBRUM_MAIN_VAULT_ACCESS` says.

    The creating admin is the agent's responsible person (R9); a role
    above write is refused (`ForbiddenError`, R28).

    One locked transaction, like `deactivate_account`: a taken username or
    a refused role leaves no rule and no token behind.
    """
    created_at = datetime.now(UTC).isoformat()
    with auth_write_lock, auth_db:
        try:
            cursor = auth_db.execute(
                """
                INSERT INTO users
                    (username, password_hash, is_admin, is_active, created_at,
                     responsible_user_id)
                VALUES (?, ?, 0, 1, ?, ?)
                """,
                (agent.username, NO_PASSWORD_HASH, created_at, admin_user_id),
            )
        except sqlite3.IntegrityError as exc:
            # The UNIQUE constraint on `users.username` is the sole arbiter,
            # as in `register_account()`.
            raise UsernameTakenError(agent.username) from exc
        user_id = cast(int, cursor.lastrowid)
        set_vault_rule_locked(auth_db, user_id, agent.vault_key, agent.role)
        if agent.vault_key != MAIN_VAULT_KEY:
            set_vault_rule_locked(auth_db, user_id, MAIN_VAULT_KEY, "none")
        token, meta = insert_api_token(
            auth_db,
            user_id,
            agent.token_name,
            read_only=agent.read_only,
            created_by=admin_user_id,
        )
    account = AccountSummary(
        id=user_id,
        username=agent.username,
        is_admin=False,
        is_active=True,
        can_sign_in=False,
        responsible_user_id=admin_user_id,
    )
    return account, token, meta


def _require_account(auth_db: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    """The account's `is_active` row, or `NotFoundError`. The caller holds
    `auth_write_lock`."""
    row = auth_db.execute(
        "SELECT is_active FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError(f"no account {user_id}")
    return cast(sqlite3.Row, row)


def list_account_tokens(
    target_user_id: int, auth_db: sqlite3.Connection
) -> list[ApiTokenMeta]:
    """Any account's tokens, metadata only, for an admin (KTD7). Raises
    `NotFoundError` for an unknown account."""
    with auth_write_lock:
        _require_account(auth_db, target_user_id)
    return list_api_tokens(target_user_id, auth_db)


def create_agent_token(
    admin_user_id: int,
    target_user_id: int,
    name: str,
    auth_db: sqlite3.Connection,
    *,
    read_only: bool,
) -> tuple[str, ApiTokenMeta]:
    """Mint a token for an agent account, with `created_by` set to the
    admin (KTD7). Raises `NotFoundError` for an unknown account and
    `ForbiddenError` for one that can sign in -- an admin never mints a
    credential that acts as a person -- or that is deactivated, whose
    token could never be used. The checks and the insert share one locked
    transaction, so the account cannot gain a password in between."""
    with auth_write_lock, auth_db:
        account = _require_account(auth_db, target_user_id)
        if can_sign_in(auth_db, target_user_id):
            raise ForbiddenError(AGENT_TOKENS_ONLY)
        if not account["is_active"]:
            raise ForbiddenError("This account is deactivated")
        return insert_api_token(
            auth_db,
            target_user_id,
            name,
            read_only=read_only,
            created_by=admin_user_id,
        )


def reassign_responsible_person(
    agent_id: int, person_id: int, auth_db: sqlite3.Connection
) -> tuple[int | None, AccountSummary]:
    """Make `person_id` the responsible person of the agent account
    `agent_id` (R9), returning who it was before and the agent as it is now.
    There is no way to clear it: the new person must be an active account
    that can sign in, never another agent.

    Raises `NotFoundError` for an unknown agent or person and
    `ForbiddenError` for an account that is not an agent, a person who is
    deactivated, or an agent as the person. The checks and the update share
    one locked transaction, so the person cannot be deactivated or the agent
    gain a password in between."""
    with auth_write_lock, auth_db:
        agent = _require_account(auth_db, agent_id)
        person = _require_account(auth_db, person_id)
        if can_sign_in(auth_db, agent_id):
            raise ForbiddenError(NOT_AN_AGENT)
        if not person["is_active"]:
            raise ForbiddenError("The responsible person must be an active account")
        if not can_sign_in(auth_db, person_id):
            raise ForbiddenError(AGENT_NOT_RESPONSIBLE)
        before = auth_db.execute(
            "SELECT responsible_user_id FROM users WHERE id = ?", (agent_id,)
        ).fetchone()[0]
        auth_db.execute(
            "UPDATE users SET responsible_user_id = ? WHERE id = ?",
            (person_id, agent_id),
        )
        username = auth_db.execute(
            "SELECT username FROM users WHERE id = ?", (agent_id,)
        ).fetchone()[0]
    summary = AccountSummary(
        id=agent_id,
        username=username,
        is_admin=False,
        is_active=bool(agent["is_active"]),
        can_sign_in=False,
        responsible_user_id=person_id,
    )
    return before, summary
