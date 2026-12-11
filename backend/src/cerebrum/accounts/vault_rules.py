from __future__ import annotations

import sqlite3

from pydantic import BaseModel

from cerebrum.accounts.service import ForbiddenError, NotFoundError, can_sign_in
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import AGENT_ROLE_CAP, ROLE_LADDER, AccessRole

# What an admin is told when giving an agent account more than write (R28).
AGENT_ROLE_REFUSED = (
    "An agent account can be given write at most: it can never be a "
    "maintainer or owner of a vault"
)


class VaultRule(BaseModel):
    """An admin's rule for one account on one vault (KTD1): a rung of the
    ladder (`AccessRole`), where `none` keeps the account out of the vault
    whatever the vault's default would allow. `vault` is the vault's current name,
    the main vault's included -- never the stored `@main` key."""

    user_id: int
    vault: str
    role: AccessRole


def list_vault_rules(auth_db: sqlite3.Connection, main_vault: str) -> list[VaultRule]:
    """Every rule, by account and then vault, with the main vault's rules
    under its current name `main_vault`.

    A row stored under `main_vault` itself is left out: it was written for
    an extra vault of that name before the main vault was renamed to it,
    and no vault can use it now (`vault_role` reads main-vault rules from
    `@main` only), so listing it would show two rules for one vault."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT user_id, vault_name, role FROM vault_rules"
            " WHERE vault_name != ? ORDER BY user_id, vault_name",
            (main_vault,),
        ).fetchall()
    return [
        VaultRule(
            user_id=row["user_id"],
            vault=_vault_name(row["vault_name"], main_vault),
            role=row["role"],
        )
        for row in rows
    ]


def _vault_name(key: str, main_vault: str) -> str:
    """The vault a rule stored under `key` is on, by its current name."""
    return main_vault if key == MAIN_VAULT_KEY else key


def set_vault_rule(
    auth_db: sqlite3.Connection, user_id: int, key: str, role: AccessRole
) -> None:
    """Give `user_id` the rule `role` on the vault stored under `key`
    (`rule_key`), replacing any rule it had there. Raises `NotFoundError`
    for an unknown account and `ForbiddenError` for a rule above `write` on an
    agent account (R28). `vault_role` reads rules fresh, so the account's
    next request follows the new rule."""
    with auth_write_lock, auth_db:
        account = auth_db.execute("SELECT 1 FROM users WHERE id = ?", (user_id,))
        if account.fetchone() is None:
            raise NotFoundError(f"no account {user_id}")
        set_vault_rule_locked(auth_db, user_id, key, role)


def set_vault_rule_locked(
    auth_db: sqlite3.Connection, user_id: int, key: str, role: AccessRole
) -> None:
    """`set_vault_rule`'s write, inside the caller's transaction: the
    caller holds `auth_write_lock`. An agent account -- one that cannot sign
    in -- is never given a rung above `AGENT_ROLE_CAP`, whoever asks (R28):
    this is the one place a rule is stored, so no route or caller can skip
    the check."""
    if ROLE_LADDER.index(role) > ROLE_LADDER.index(AGENT_ROLE_CAP) and not (
        can_sign_in(auth_db, user_id)
    ):
        raise ForbiddenError(AGENT_ROLE_REFUSED)
    auth_db.execute(
        "INSERT INTO vault_rules (user_id, vault_name, role) VALUES (?, ?, ?)"
        " ON CONFLICT (user_id, vault_name) DO UPDATE SET role = excluded.role",
        (user_id, key, role),
    )


def delete_vault_rule(auth_db: sqlite3.Connection, user_id: int, key: str) -> None:
    """Remove `user_id`'s rule on the vault stored under `key`, so the
    vault's default applies again. Removing a rule that isn't there is no
    error: the account ends up without one either way."""
    with auth_write_lock, auth_db:
        auth_db.execute(
            "DELETE FROM vault_rules WHERE user_id = ? AND vault_name = ?",
            (user_id, key),
        )
