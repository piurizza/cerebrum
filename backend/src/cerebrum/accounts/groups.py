"""Vault access for the identity provider's groups.

A group rule gives a level on one vault to everyone in a provider group. Who
is in one is known at a provider sign-in only, from the ID token, so
`remember_groups` replaces the account's list then. An API token never signs
in, and a session can go on for long: a list is good for
`OIDC_GROUP_ACCESS_DAYS` after the sign-in that brought it, and someone taken
out of a group keeps its access for that long at most.

A group only ever adds access: `vault_role` takes the higher of it and the
vault's default, and an account's own rule comes before both. If a group could
take access away, a list that ran out would give it back.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, StringConstraints

from cerebrum.accounts.oidc import VerifiedIdentity
from cerebrum.accounts.vault_access import STILL_LINKED, group_parameters
from cerebrum.accounts.vault_identity import VAULT_ID_OF_KEY, require_vault_id
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import GroupAccessRole, get_settings

logger = logging.getLogger(__name__)

MAX_GROUP_NAME = 256

GroupName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_GROUP_NAME),
]


class GroupRule(BaseModel):
    """What everyone in the provider group `group` may do in a vault."""

    group: str
    role: GroupAccessRole
    # Accounts whose last sign-in with the provider named this group.
    members: int


def remember_groups(
    auth_db: sqlite3.Connection, user_id: int, identity: VerifiedIdentity
) -> None:
    """Replace what is known of the account's groups with what the provider
    just said. The caller holds `auth_write_lock` and the transaction."""
    now = datetime.now(UTC).isoformat(timespec="seconds")
    names = {name for name in identity.groups if 0 < len(name) <= MAX_GROUP_NAME}
    if len(names) != len(identity.groups):
        logger.warning(
            "OIDC sign-in: left out group names longer than %d characters for"
            " account %s",
            MAX_GROUP_NAME,
            user_id,
        )
    forget_groups(auth_db, user_id)
    auth_db.executemany(
        "INSERT INTO group_members (user_id, group_name, issuer, signed_in_at)"
        " VALUES (?, ?, ?, ?)",
        [(user_id, name, identity.issuer, now) for name in sorted(names)],
    )


def forget_groups(auth_db: sqlite3.Connection, user_id: int) -> None:
    """The caller holds `auth_write_lock` and the transaction."""
    auth_db.execute("DELETE FROM group_members WHERE user_id = ?", (user_id,))


def group_access_ends(auth_db: sqlite3.Connection, user_id: int) -> str | None:
    """Until when the account's groups give it a vault without another
    sign-in, or `None` when no group of its has a rule. A vault where the
    account has a rule of its own doesn't count: that comes first."""
    issuer, since = group_parameters()
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT min(group_members.signed_in_at) AS oldest FROM group_members"
            " JOIN group_rules ON group_rules.group_name = group_members.group_name"
            " JOIN vaults ON vaults.id = group_rules.vault_id"
            " WHERE group_members.user_id = ? AND group_members.issuer = ?"
            " AND group_members.signed_in_at > ? AND vaults.removed_at IS NULL"
            f" AND {STILL_LINKED} AND NOT EXISTS (SELECT 1 FROM vault_rules"
            "  WHERE vault_rules.vault_id = vaults.id"
            "  AND vault_rules.user_id = group_members.user_id)",
            (user_id, issuer, since),
        ).fetchone()
    if row["oldest"] is None:
        return None
    days = timedelta(days=get_settings().oidc_group_access_days)
    ends = datetime.fromisoformat(row["oldest"]) + days
    return ends.isoformat(timespec="seconds")


def list_group_rules(auth_db: sqlite3.Connection, key: str) -> list[GroupRule]:
    """The group rules on the vault `key` names, by group."""
    issuer, since = group_parameters()
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT group_name, role,"
            " (SELECT count(*) FROM group_members"
            "  JOIN users ON users.id = group_members.user_id"
            "  WHERE group_members.group_name = group_rules.group_name"
            "  AND users.is_active AND group_members.issuer = ?"
            f"  AND group_members.signed_in_at > ? AND {STILL_LINKED}) AS members"
            f" FROM group_rules WHERE vault_id = {VAULT_ID_OF_KEY}"
            " ORDER BY group_name",
            (issuer, since, key),
        ).fetchall()
    return [
        GroupRule(group=row["group_name"], role=row["role"], members=row["members"])
        for row in rows
    ]


def set_group_rule(
    auth_db: sqlite3.Connection, key: str, group: str, role: GroupAccessRole
) -> None:
    """Give the group `role` on the vault `key` names, replacing its rule."""
    with auth_write_lock, auth_db:
        auth_db.execute(
            "INSERT INTO group_rules (vault_id, group_name, role) VALUES (?, ?, ?)"
            " ON CONFLICT (vault_id, group_name) DO UPDATE SET role = excluded.role",
            (require_vault_id(auth_db, key), group, role),
        )


def delete_group_rule(auth_db: sqlite3.Connection, key: str, group: str) -> bool:
    """Remove the group's rule there; whether there was one."""
    with auth_write_lock, auth_db:
        cursor = auth_db.execute(
            f"DELETE FROM group_rules WHERE vault_id = {VAULT_ID_OF_KEY}"
            " AND group_name = ?",
            (key, group),
        )
    return cursor.rowcount > 0
