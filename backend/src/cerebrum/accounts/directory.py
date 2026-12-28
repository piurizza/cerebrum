from __future__ import annotations

from pydantic import BaseModel

from cerebrum.accounts.vault_access import admins_use_every_vault
from cerebrum.auth_db import AccountsStore


class AccountDirectoryEntry(BaseModel):
    """An account a vault owner may pick: its id and username, and nothing
    else about it (KTD17). There is no display name to share: an account has
    a username only."""

    id: int
    username: str


def list_account_directory(auth_db: AccountsStore) -> list[AccountDirectoryEntry]:
    """The accounts a vault owner can give access to, by id: the active
    ones, people and agents alike. Admins are left out where they use every vault
    whatever a rule says, as a rule for one would change nothing."""
    with auth_db.reading() as conn:
        rows = conn.execute(
            "SELECT id, username FROM users"
            " WHERE is_active AND NOT (is_admin AND %s) ORDER BY id",
            (admins_use_every_vault(),),
        ).fetchall()
    return [
        AccountDirectoryEntry(id=row["id"], username=row["username"]) for row in rows
    ]
