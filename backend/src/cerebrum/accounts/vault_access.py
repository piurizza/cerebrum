from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import (
    AGENT_ROLE_CAP,
    DEFAULT_ACCESS_CAP,
    ROLE_LADDER,
    AccessRole,
    VaultConfig,
    get_settings,
)

# What an account may do in a vault, when it may do anything: the ladder
# without its `none` rung (R5). Each level includes the ones below it.
VaultRole = Literal["read", "propose", "write", "maintainer", "owner"]

# The `vaults.key` of the main vault. No vault name can be it (names start
# with a letter or digit), and it stays the same when `CEREBRUM_VAULT_NAME`
# renames the main vault, so its rules follow.
MAIN_VAULT_KEY = "@main"


def rule_key(vault: VaultConfig) -> str:
    """The `vaults.key` of `vault`: what its rules and policy are looked up
    by (`vault_identity` resolves it to the vault's id)."""
    return MAIN_VAULT_KEY if vault.is_default else vault.name


def name_of_key(key: str) -> str:
    """The name of the vault with `rule_key` `key`."""
    if key == MAIN_VAULT_KEY:
        return get_settings().vault_configs()[0].name
    return key


def at_least(level: AccessRole | None, required: AccessRole) -> bool:
    """Whether `level` is `required` or higher on the ladder. No level at
    all (`None`, an account that may not use the vault) is never enough."""
    if level is None:
        return False
    return ROLE_LADDER.index(level) >= ROLE_LADDER.index(required)


def lower_of(level: AccessRole, cap: AccessRole) -> AccessRole:
    """The lower of two ladder levels: how a cap is applied."""
    return level if ROLE_LADDER.index(level) <= ROLE_LADDER.index(cap) else cap


def admins_use_every_vault() -> bool:
    """Whether an admin reads and changes every vault, without a rule."""
    return get_settings().cerebrum_admins_use_every_vault


def main_access_lock() -> str | None:
    """The variable that sets the main vault's default access
    (`CEREBRUM_MAIN_VAULT_ACCESS`) when it is non-blank, `None` when blank or
    unset. A set variable wins over what an owner stored in the app, and
    locks it (KTD6)."""
    return get_settings().env_var_for("cerebrum_main_vault_access")


def default_level(vault: VaultConfig, stored: str | None) -> AccessRole:
    """What `vault` gives a person without a rule, never above `write`. In
    this order: the main vault's variable when it is non-blank, the default
    stored in the vault's `vault_policy` row (`stored`), then the vault's
    configured default."""
    if vault.is_default and main_access_lock() is not None:
        stored = None
    return lower_of(
        cast(AccessRole, stored) if stored else vault.access_without_rule,
        DEFAULT_ACCESS_CAP,
    )


# Whether the account of a `group_members` row is still linked to the provider
# that named the group.
STILL_LINKED = """EXISTS (SELECT 1 FROM oidc_identities
    WHERE oidc_identities.user_id = group_members.user_id
    AND oidc_identities.issuer = group_members.issuer)"""

# The level the groups of `users.id` give on `vaults.id`, or NULL, as a column
# of a query over both. `group_parameters` holds its two values.
_GROUP_ROLE = f"""
(SELECT group_rules.role FROM group_members
  JOIN group_rules ON group_rules.group_name = group_members.group_name
  WHERE group_members.user_id = users.id AND users.kind = 'person'
    AND group_rules.vault_id = vaults.id
    AND group_members.issuer = ? AND group_members.signed_in_at > ?
    AND {STILL_LINKED}
  ORDER BY CASE group_rules.role
    WHEN 'write' THEN 3 WHEN 'propose' THEN 2 ELSE 1 END DESC
  LIMIT 1)
"""


def group_parameters() -> tuple[str, str]:
    """The values of `_GROUP_ROLE`: the configured provider, so that a list from
    a former one counts for nothing, and the oldest sign-in that still counts."""
    settings = get_settings()
    issuer = settings.oidc_issuer if settings.oidc_enabled else None
    since = datetime.now(UTC) - timedelta(days=settings.oidc_group_access_days)
    return issuer or "", since.isoformat(timespec="seconds")


def vault_role(
    auth_db: sqlite3.Connection,
    user_id: str,
    vault: VaultConfig,
    *,
    to_manage: bool = False,
) -> VaultRole | None:
    """What the account `user_id` may do in `vault`: a ladder level, or
    nothing (`None`). The one place that decides an account's vault
    access -- REST and MCP both ask it. A read-only token's cap is applied
    on top, by `vaults.caller_role`.

    In this order:
    1. An admin acts as the vault's `owner`, and rules on admin accounts
       are ignored. With `CEREBRUM_ADMINS_USE_EVERY_VAULT` off that is so only
       `to_manage` the vault (its access and preferences). For its notes an
       admin is then an account like others, with at least `read` while an
       emergency access lasts (`accounts/emergency.py`).
    2. The account's rule on the vault gives its level; `none` gives nothing.
    3. Otherwise, for a person, the higher of what the identity provider's
       groups give (`accounts/groups.py`) and the vault's default: the
       `access_without_rule` in its `vault_policy` row when it has one,
       else `CEREBRUM_MAIN_VAULT_ACCESS` on the main vault and nothing
       elsewhere. On the main vault a non-blank `CEREBRUM_MAIN_VAULT_ACCESS`
       comes first and the stored default only shows if it is removed. A
       default is never above `write`. An agent account (kind `agent`) has
       no default: without a rule it gets nothing.
    4. An agent account is capped at `write` (R28), whatever the rule or
       an admin flag says.
    5. A read-only vault caps the answer at `read`.

    `is_admin`, the rule and the default are read fresh on every call, in
    one locked read, never from a token claim -- for the same reason as
    `api/deps.py`'s `require_admin`: a demoted admin, or an account whose
    rule changed, gets the new answer on their next request. A missing
    account gets nothing."""
    key = rule_key(vault)
    issuer, since = group_parameters()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT users.is_admin, vault_rules.role,"
            " vault_policy.access_without_rule AS vault_default,"
            " users.kind = 'agent' AS is_agent,"
            " users.is_admin AND EXISTS (SELECT 1 FROM emergency_access AS e"
            "  WHERE e.vault_id = vaults.id AND e.user_id = users.id"
            "  AND e.expires_at > ?) AS in_emergency,"
            f" {_GROUP_ROLE} AS group_role"
            " FROM users"
            " LEFT JOIN vaults ON vaults.key = ? AND vaults.removed_at IS NULL"
            " LEFT JOIN vault_rules ON vault_rules.user_id = users.id"
            " AND vault_rules.vault_id = vaults.id"
            " LEFT JOIN vault_policy ON vault_policy.vault_id = vaults.id"
            " WHERE users.id = ?",
            (now, issuer, since, key, user_id),
        ).fetchone()
    if row is None:
        return None
    role: AccessRole
    if row["is_admin"] and (to_manage or admins_use_every_vault()):
        role = "owner"
    elif row["role"] is not None:
        role = row["role"]
    elif row["is_agent"]:
        # A vault's default is for people. An agent reaches a vault through
        # an explicit rule only, so a default somebody sets never widens
        # what an agent made for another vault can reach.
        role = "none"
    else:
        role = default_level(vault, row["vault_default"])
        if row["group_role"] is not None and at_least(row["group_role"], role):
            role = row["group_role"]
    if row["in_emergency"] and not at_least(role, "read"):
        role = "read"
    if role == "none":
        return None
    if row["is_agent"]:
        role = lower_of(role, AGENT_ROLE_CAP)
    if vault.read_only:
        role = lower_of(role, "read")
    return _as_vault_role(role)


def _as_vault_role(role: AccessRole) -> VaultRole:
    """`role` narrowed to a level that gives access."""
    if role == "none":
        raise ValueError("no access is not a vault role")
    return role
