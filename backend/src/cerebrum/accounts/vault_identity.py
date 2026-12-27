"""A vault's identity in the accounts database (`vaults`, see
database/migrations/0001_accounts.sql): the stable id that rules and policy
hang off, so a name that comes to mean a different folder never inherits what
was set for the old one.

Everything else addresses a vault by its key (`vault_access.rule_key`: the
name, or `@main` for the main vault) and resolves it here to the id it
means right now. That is one indexed read on a table of a few rows, done
inside the query that needs it (`vault_access.vault_role`) or by
`vault_id_for_key`, so there is no cache to invalidate when a vault is
created, removed, restored or reconciled.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from cerebrum.accounts.service import NotFoundError
from cerebrum.accounts.vault_access import rule_key
from cerebrum.auth_db import AccountsStore, Connection, Row, one
from cerebrum.settings import VaultConfig

logger = logging.getLogger(__name__)

# The id a key means, for the rest of the accounts code. A key names the
# vault not removed; failing that, the removed runtime vault of that name
# (it keeps its name, and its rules, until it is restored). A retired main
# or env vault is a name that began to mean another vault, so it names
# nothing. Every use of this takes the key as its one parameter.
VAULT_ID_OF_KEY = (
    "(SELECT id FROM vaults WHERE key = %s"
    " AND (removed_at IS NULL OR source = 'runtime')"
    " ORDER BY removed_at IS NULL DESC, id DESC LIMIT 1)"
)


def vault_id_for_key(conn: Connection, key: str) -> int | None:
    """The id of the vault `key` names now, or `None` when it names none."""
    row = conn.execute(f"SELECT {VAULT_ID_OF_KEY} AS id", (key,))
    vault_id: int | None = one(row)["id"]
    return vault_id


def require_vault_id(conn: Connection, key: str) -> int:
    """`vault_id_for_key`, or `NotFoundError` for a key no vault has. A vault
    the server serves always has a row (`reconcile_vaults`, runtime vault
    creation), so this only fails for a caller that skipped them."""
    vault_id = vault_id_for_key(conn, key)
    if vault_id is None:
        raise NotFoundError(f"no vault {key!r}")
    return vault_id


def reconcile_vaults(auth_db: AccountsStore, configs: Sequence[VaultConfig]) -> None:
    """Bring the `vaults` rows of the main vault and the env vaults in line
    with what the settings serve now. `configs` is `Settings.vault_configs()`,
    the main vault first. Runs at startup, before anything reads a rule, and
    again is harmless.

    Each configured vault keeps the row that carries its key, so its rules
    and policy stay -- and gets `last_root` and `last_seen_at` updated --
    unless it is a different vault that took the name over. It is, exactly
    when all of these hold:

    - the row has been absent: an earlier startup found the settings not
      listing it (`absent_since`);
    - the row knows its folder (`last_root`), and it is not this one.

    Then the old row is retired (`removed_at`) and the vault gets a new row,
    so a name reused for another folder starts with no rules and no policy.
    Both conditions are needed: a vault configured at every startup keeps
    its row when its folder moves (the main vault's folder is moved, or an
    env vault's `path` edited, with the rules staying), and a vault taken
    out of `CEREBRUM_VAULTS` and listed again at the same folder gets its
    rules back. A row from an upgrade has no folder yet, so it matches
    whatever folder comes first. A key whose row was removed has none to
    keep, so it too starts new.

    A main or env row the settings no longer list is kept, stamped
    `absent_since` the first time and its `last_seen_at` left as it was --
    except one named like the main vault now (it renamed itself onto that
    name), which is retired: a name belongs to one vault. Removed runtime
    vaults and runtime vaults in general are not touched here
    (`runtime_vaults.py`)."""
    now = datetime.now(UTC)
    with auth_db.writing() as conn:
        rows = {
            row["key"]: row
            for row in conn.execute(
                "SELECT id, key, last_root, absent_since FROM vaults"
                " WHERE removed_at IS NULL AND source != 'runtime'"
            )
        }
        for config in configs:
            _reconcile_one(conn, config, rows.get(rule_key(config)), now)
        configured = {rule_key(config) for config in configs}
        main_name = configs[0].name
        for key, row in rows.items():
            if key in configured:
                continue
            if key == main_name:
                _retire(conn, row["id"], now)
            elif row["absent_since"] is None:
                conn.execute(
                    "UPDATE vaults SET absent_since = %s WHERE id = %s",
                    (now, row["id"]),
                )


def _reconcile_one(
    conn: Connection,
    config: VaultConfig,
    row: Row | None,
    now: datetime,
) -> None:
    key = rule_key(config)
    root = str(config.root)
    if row is not None and _took_the_name_over(row, root):
        logger.warning(
            "vault %r is now the folder %s, not %s, and it was not served in "
            "between: it starts with no access rules and no vault settings",
            config.name,
            root,
            row["last_root"],
        )
        _retire(conn, row["id"], now)
        row = None
    if row is None:
        set_history_aside(conn, key, root)
        conn.execute(
            "INSERT INTO vaults (key, source, created_at, last_root, last_seen_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (key, "main" if config.is_default else "env", now, root, now),
        )
        return
    conn.execute(
        "UPDATE vaults SET last_root = %s, last_seen_at = %s, absent_since = NULL"
        " WHERE id = %s",
        (root, now, row["id"]),
    )


def set_history_aside(conn: Connection, key: str, root: str) -> None:
    """Called before the vault `key` in the folder `root` gets a row of its own.
    When the last vault of that name was another folder, its history gets a name
    that no vault can have: nobody may read there what was in the other."""
    conn.execute(
        "UPDATE histories SET vault = format('%%s (vault %%s)', vault, old.id)"
        " FROM (SELECT id, last_root FROM vaults WHERE key = %(key)s"
        "  ORDER BY id DESC LIMIT 1) AS old"
        " WHERE vault = %(key)s AND old.last_root IS DISTINCT FROM %(root)s",
        {"key": key, "root": root},
    )


def _took_the_name_over(row: Row, root: str) -> bool:
    return (
        row["absent_since"] is not None
        and row["last_root"] is not None
        and row["last_root"] != root
    )


def _retire(conn: Connection, vault_id: int, now: datetime) -> None:
    conn.execute("UPDATE vaults SET removed_at = %s WHERE id = %s", (now, vault_id))
