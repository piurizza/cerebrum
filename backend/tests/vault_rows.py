"""Rows in the accounts database's `vaults`, `vault_rules` and `vault_policy`,
written straight in, for tests that need a rule or a default without going
through a route. A vault is addressed by its key (`rule_key`: the name, or
`@main` for the main vault), as the code under test does."""

from __future__ import annotations

from datetime import UTC, datetime

from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.auth_db import AccountsStore, one
from tests.accounts_sql import run


def vault_id(auth_db: AccountsStore, key: str) -> int:
    """The id of the vault `key` names now (the live row), added as an env
    vault -- or the main vault for `@main` -- when there is none yet. Commits."""
    with auth_db.writing() as conn:
        row = conn.execute(
            "SELECT id FROM vaults WHERE key = %s AND removed_at IS NULL", (key,)
        ).fetchone()
        if row is not None:
            return int(row["id"])
        cursor = conn.execute(
            "INSERT INTO vaults (key, source, created_at) VALUES (%s, %s, %s)"
            " RETURNING id",
            (
                key,
                "main" if key == MAIN_VAULT_KEY else "env",
                datetime.now(UTC).isoformat(),
            ),
        )
        return int(one(cursor)["id"])


def add_rule(auth_db: AccountsStore, user_id: int, key: str, role: str) -> None:
    """A rule for `user_id` on the vault `key` names, straight into the table
    (the account's rule there is replaced)."""
    vault = vault_id(auth_db, key)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO vault_rules (vault_id, user_id, role) VALUES (%s, %s, %s)"
            " ON CONFLICT (vault_id, user_id) DO UPDATE SET role = excluded.role",
            (vault, user_id, role),
        )


def set_default(auth_db: AccountsStore, key: str, level: str) -> None:
    """The vault `key` names gets the default access `level`, straight into
    the table."""
    vault = vault_id(auth_db, key)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO vault_policy (vault_id, access_without_rule) VALUES (%s, %s)"
            " ON CONFLICT (vault_id) DO UPDATE SET"
            " access_without_rule = excluded.access_without_rule",
            (vault, level),
        )


def rules_on(auth_db: AccountsStore, key: str) -> list[tuple[int, str]]:
    """`(user_id, role)` of every rule on the vault `key` names, by account."""
    rows = run(
        auth_db,
        "SELECT vault_rules.user_id, vault_rules.role FROM vault_rules"
        " JOIN vaults ON vaults.id = vault_rules.vault_id"
        " WHERE vaults.key = %s AND vaults.removed_at IS NULL"
        " ORDER BY vault_rules.user_id",
        (key,),
    ).fetchall()
    return [(int(row["user_id"]), str(row["role"])) for row in rows]
