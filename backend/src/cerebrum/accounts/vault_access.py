from __future__ import annotations

import sqlite3
from typing import Literal

from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import VaultConfig

VaultRole = Literal["write", "read"]

# The `vault_rules.vault_name` of a rule on the main vault. No vault name
# can be it (names start with a letter or digit), and it stays the same
# when `CEREBRUM_VAULT_NAME` renames the main vault, so the rule follows.
MAIN_VAULT_KEY = "@main"


def rule_key(vault: VaultConfig) -> str:
    """The `vault_rules.vault_name` that rules on `vault` are stored under."""
    return MAIN_VAULT_KEY if vault.is_default else vault.name


def vault_role(
    auth_db: sqlite3.Connection, user_id: str, vault: VaultConfig
) -> VaultRole | None:
    """What the account `user_id` may do in `vault`: `write`, `read`, or
    nothing (`None`). The one place that decides an account's vault
    access -- REST and MCP both ask it. A read-only token's cap is applied
    on top, by `vaults.caller_role`.

    In this order:
    1. An admin gets `write`, and rules on admin accounts are ignored.
    2. The account's rule on the vault gives its role; `none` gives nothing.
    3. Otherwise the vault's `access_without_rule` applies:
       `CEREBRUM_MAIN_VAULT_ACCESS` on the main vault, nothing elsewhere.
    4. A read-only vault caps the answer at `read`.

    `is_admin` and the rule are read fresh on every call, in one locked
    read, never from a token claim -- for the same reason as `api/deps.py`'s
    `require_admin`: a demoted admin, or an account whose rule changed,
    gets the new answer on their next request. A missing account gets
    nothing."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT users.is_admin, vault_rules.role FROM users"
            " LEFT JOIN vault_rules ON vault_rules.user_id = users.id"
            " AND vault_rules.vault_name = ?"
            " WHERE users.id = ?",
            (rule_key(vault), user_id),
        ).fetchone()
    if row is None:
        return None
    if row["is_admin"]:
        role = "write"
    elif row["role"] is not None:
        role = row["role"]
    else:
        role = vault.access_without_rule
    if role == "none":
        return None
    # `propose` is stored but not given out yet: it is no more than `read`
    # until proposals exist, so a stored one never lets a write through.
    return "read" if vault.read_only or role in ("read", "propose") else "write"
