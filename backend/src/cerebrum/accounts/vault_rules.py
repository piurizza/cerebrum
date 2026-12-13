from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime

from pydantic import BaseModel

from cerebrum.accounts.service import (
    ForbiddenError,
    NotFoundError,
    can_sign_in,
)
from cerebrum.accounts.vault_access import (
    MAIN_VAULT_KEY,
    at_least,
    default_level,
    lower_of,
    rule_key,
)
from cerebrum.accounts.vault_identity import (
    VAULT_ID_OF_KEY,
    require_vault_id,
    vault_id_for_key,
)
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import AGENT_ROLE_CAP, AccessRole, VaultConfig

logger = logging.getLogger(__name__)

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

    A vault only a rule still names is listed too -- one taken out of
    `CEREBRUM_VAULTS`, or a removed runtime vault -- so its rules can be
    removed. A vault whose name now belongs to another one was retired
    (`vault_identity.reconcile_vaults`), and its rules are left out."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT vault_rules.user_id, vaults.key, vault_rules.role"
            " FROM vault_rules JOIN vaults ON vaults.id = vault_rules.vault_id"
            " WHERE vaults.removed_at IS NULL OR vaults.source = 'runtime'"
            " ORDER BY vault_rules.user_id, vaults.key",
        ).fetchall()
    return [
        VaultRule(
            user_id=row["user_id"],
            vault=_vault_name(row["key"], main_vault),
            role=row["role"],
        )
        for row in rows
    ]


def _vault_name(key: str, main_vault: str) -> str:
    """The vault a rule stored under `key` is on, by its current name."""
    return main_vault if key == MAIN_VAULT_KEY else key


def set_vault_rule_locked(
    auth_db: sqlite3.Connection, user_id: int, key: str, role: AccessRole
) -> None:
    """Give `user_id` the rule `role` on the vault `key` (`rule_key`) names,
    replacing any rule it had there, inside the caller's transaction: the
    caller holds `auth_write_lock`. `vault_role` reads rules fresh, so the
    account's next request follows the new rule.

    An agent account -- one that cannot sign in -- is never given a rung
    above `AGENT_ROLE_CAP`, whoever asks (R28): this is the one place a
    rule is stored, so no route or caller can skip the check. Raises
    `ForbiddenError` for one, and `NotFoundError` for a key no vault has."""
    if not at_least(AGENT_ROLE_CAP, role) and not can_sign_in(auth_db, user_id):
        raise ForbiddenError(AGENT_ROLE_REFUSED)
    auth_db.execute(
        "INSERT INTO vault_rules (vault_id, user_id, role) VALUES (?, ?, ?)"
        " ON CONFLICT (vault_id, user_id) DO UPDATE SET role = excluded.role",
        (require_vault_id(auth_db, key), user_id, role),
    )


# What a vault owner is told when a change would leave their vault with no
# owner of its own. Admins always count as owners, so a vault with none is
# managed by admins only: removing the last owner rule is an admin's to do.
LAST_OWNER_REFUSED = (
    "A vault keeps an owner: make someone else its owner first, "
    "or ask an admin to change it"
)


def list_vault_rules_on(
    auth_db: sqlite3.Connection, key: str, vault: str
) -> list[VaultRule]:
    """The rules on the one vault `key` names, called `vault`, by account.
    A rule on an admin account is left out: admins use every vault whatever a
    rule says, so it changes nothing."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT vault_rules.user_id, vault_rules.role FROM vault_rules"
            " JOIN users ON users.id = vault_rules.user_id"
            f" WHERE vault_rules.vault_id = {VAULT_ID_OF_KEY} AND NOT users.is_admin"
            " ORDER BY vault_rules.user_id",
            (key,),
        ).fetchall()
    return [
        VaultRule(user_id=row["user_id"], vault=vault, role=row["role"]) for row in rows
    ]


def _refuse_last_owner_loss(
    auth_db: sqlite3.Connection,
    acting_user_id: int,
    user_id: int,
    key: str,
    new_role: AccessRole | None,
) -> None:
    """Refuse (`ForbiddenError`) a change by a non-admin that takes the
    owner rule from the vault's last standing owner: an active, non-admin
    account with an `owner` rule. `new_role` is `None` for a removal. The
    caller holds `auth_write_lock` and the transaction."""
    admin = auth_db.execute(
        "SELECT is_admin FROM users WHERE id = ?", (acting_user_id,)
    ).fetchone()
    if admin is not None and admin["is_admin"]:
        return
    vault_id = vault_id_for_key(auth_db, key)
    current = auth_db.execute(
        "SELECT role FROM vault_rules WHERE vault_id = ? AND user_id = ?",
        (vault_id, user_id),
    ).fetchone()
    if current is None or current["role"] != "owner" or new_role == "owner":
        return
    other = auth_db.execute(
        "SELECT 1 FROM vault_rules JOIN users ON users.id = vault_rules.user_id"
        " WHERE vault_rules.vault_id = ? AND vault_rules.role = 'owner'"
        " AND vault_rules.user_id != ? AND users.is_active AND NOT users.is_admin",
        (vault_id, user_id),
    ).fetchone()
    if other is None:
        raise ForbiddenError(LAST_OWNER_REFUSED)


def set_vault_rule_by(
    auth_db: sqlite3.Connection,
    acting_user_id: int,
    user_id: int,
    key: str,
    role: AccessRole,
) -> None:
    """Give `user_id` the rule `role` on the vault `key` names, replacing
    any rule it had there; made by the vault owner or admin
    `acting_user_id`. Raises `NotFoundError` for an unknown account and
    `ForbiddenError` for a rule above `write` on an agent account (R28),
    and a non-admin may not lower the vault's last owner
    (`LAST_OWNER_REFUSED`). Checked and written in one transaction, so two
    owners stepping down at once cannot both succeed."""
    with auth_write_lock, auth_db:
        account = auth_db.execute("SELECT 1 FROM users WHERE id = ?", (user_id,))
        if account.fetchone() is None:
            raise NotFoundError(f"no account {user_id}")
        _refuse_last_owner_loss(auth_db, acting_user_id, user_id, key, role)
        set_vault_rule_locked(auth_db, user_id, key, role)


def delete_vault_rule_by(
    auth_db: sqlite3.Connection, acting_user_id: int, user_id: int, key: str
) -> None:
    """Remove `user_id`'s rule on the vault `key` names, made by
    `acting_user_id`, so a person gets the vault's default again and an
    agent nothing. Removing a rule that isn't there is no error. A
    non-admin may not remove the vault's last owner's rule
    (`LAST_OWNER_REFUSED`)."""
    with auth_write_lock, auth_db:
        _refuse_last_owner_loss(auth_db, acting_user_id, user_id, key, None)
        auth_db.execute(
            "DELETE FROM vault_rules WHERE user_id = ?"
            f" AND vault_id = {VAULT_ID_OF_KEY}",
            (user_id, key),
        )


# The `startup_backfills` row that says `backfill_agent_rules` has listed
# the vaults that existed then in `agent_rules_owed`.
AGENT_RULES_BACKFILL = "agent-vault-rules"


def backfill_agent_rules(
    auth_db: sqlite3.Connection, vaults: Iterable[VaultConfig]
) -> int:
    """`backfill_agent_rules_locked` in its own locked transaction, for
    startup: `vaults` is every vault the server serves now, the main vault
    and the runtime vaults included -- the reason this runs at startup
    rather than as a migration step."""
    with auth_write_lock, auth_db:
        return backfill_agent_rules_locked(auth_db, vaults)


def backfill_agent_rules_locked(
    auth_db: sqlite3.Connection, vaults: Iterable[VaultConfig]
) -> int:
    """Give every agent account an explicit rule on each of `vaults` that
    existed before this version and it reaches through a default, equal to
    what that default gives it (capped at `AGENT_ROLE_CAP`). A vault's
    default applies to people only from this version on, so without these
    rules an agent that worked the day before would lose the vault. An
    agent that already has a rule on a vault keeps it; an admin account is
    skipped, as it ignores rules.

    The first time it runs on an accounts database it lists every vault
    there is in `agent_rules_owed` and marks that done in
    `startup_backfills`. Each vault then gets its rules the first time it is
    among `vaults` -- served at that start, at a later one (an env vault
    left out of `CEREBRUM_VAULTS` for a while), or restored
    (`runtime_vaults.restore_vault`) -- and leaves the list, so it never
    gets them twice and a rule an admin removes later stays removed. A
    vault made after the first run was never on the list. Returns how many
    rules it wrote. The caller holds `auth_write_lock` and the
    transaction."""
    done = auth_db.execute(
        "SELECT 1 FROM startup_backfills WHERE name = ?", (AGENT_RULES_BACKFILL,)
    ).fetchone()
    if done is None:
        auth_db.execute("INSERT INTO agent_rules_owed (vault_id) SELECT id FROM vaults")
        auth_db.execute(
            "INSERT INTO startup_backfills (name, done_at) VALUES (?, ?)",
            (AGENT_RULES_BACKFILL, datetime.now(UTC).isoformat()),
        )
    written = 0
    for vault in vaults:
        written += _backfill_vault(auth_db, vault)
    if written:
        logger.info("gave agent accounts %d explicit vault rules", written)
    return written


def _backfill_vault(auth_db: sqlite3.Connection, vault: VaultConfig) -> int:
    """`backfill_agent_rules_locked` for one vault; the caller holds the lock
    and the transaction."""
    key = rule_key(vault)
    vault_id = vault_id_for_key(auth_db, key)
    if vault_id is None:
        return 0
    owed = auth_db.execute(
        "DELETE FROM agent_rules_owed WHERE vault_id = ? RETURNING vault_id",
        (vault_id,),
    ).fetchone()
    if owed is None:
        return 0
    stored = auth_db.execute(
        "SELECT access_without_rule FROM vault_policy WHERE vault_id = ?", (vault_id,)
    ).fetchone()
    level = default_level(vault, stored["access_without_rule"] if stored else None)
    if not at_least(level, "read"):
        return 0
    level = lower_of(level, AGENT_ROLE_CAP)
    agents = auth_db.execute(
        "SELECT users.id FROM users"
        " WHERE NOT users.is_admin AND users.kind = 'agent'"
        " AND NOT EXISTS ("
        "   SELECT 1 FROM vault_rules"
        "   WHERE vault_rules.user_id = users.id AND vault_rules.vault_id = ?)",
        (vault_id,),
    ).fetchall()
    for agent in agents:
        set_vault_rule_locked(auth_db, agent["id"], key, level)
    return len(agents)
