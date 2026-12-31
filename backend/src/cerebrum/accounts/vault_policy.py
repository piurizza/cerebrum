from __future__ import annotations

import logging
import math
import time
from typing import get_args

from pydantic import BaseModel

from cerebrum.accounts.vault_access import (
    at_least,
    default_level,
    main_access_lock,
    rule_key,
)
from cerebrum.accounts.vault_identity import require_vault_id, vault_id_for_key
from cerebrum.auth_db import AccountsStore, Connection
from cerebrum.settings import AccessRole, DefaultAccessRole, VaultConfig

logger = logging.getLogger(__name__)


class VaultPolicy(BaseModel):
    """The policy of one vault, stored in `vault_policy` under the vault's
    id (looked up by its `rule_key`, KTD18) and set by its owner, its
    maintainer or an admin. A field left `None` falls back to the instance
    default.

    `access_without_rule` is what an account without a rule may do in the
    vault. It stops at `write` (R5): a vault never hands out maintainer or
    owner by default."""

    access_without_rule: DefaultAccessRole | None = None
    review_period_days: int | None = None


_SECONDS_KEPT = 10

_DEFAULT_ACCESS_CHOICES: tuple[str, ...] = get_args(DefaultAccessRole)


def _read_locked(conn: Connection, key: str) -> VaultPolicy:
    """The stored settings."""
    vault_id = vault_id_for_key(conn, key)
    row = conn.execute(
        "SELECT access_without_rule, review_period_days FROM vault_policy"
        " WHERE vault_id = %s",
        (vault_id,),
    ).fetchone()
    if row is None:
        return VaultPolicy()
    return VaultPolicy(
        access_without_rule=row["access_without_rule"],
        review_period_days=row["review_period_days"],
    )


def _store_locked(conn: Connection, key: str, policy: VaultPolicy) -> None:
    """Replace the stored settings."""
    _check_default_access(policy.access_without_rule)
    _check_review_period(policy.review_period_days)
    conn.execute(
        "INSERT INTO vault_policy"
        " (vault_id, access_without_rule, review_period_days)"
        " VALUES (%s, %s, %s)"
        " ON CONFLICT (vault_id) DO UPDATE SET"
        " access_without_rule = excluded.access_without_rule,"
        " review_period_days = excluded.review_period_days",
        (
            require_vault_id(conn, key),
            policy.access_without_rule,
            policy.review_period_days,
        ),
    )


def _check_default_access(level: AccessRole | None) -> None:
    if level is not None and level not in _DEFAULT_ACCESS_CHOICES:
        raise ValueError(
            "a vault's default access is none, read, propose or write at most, "
            f"not {level}"
        )


def _check_review_period(days: int | None) -> None:
    if days is not None and days < 1:
        raise ValueError("the review period is at least one day")


def get_vault_policy(auth_db: AccountsStore, key: str) -> VaultPolicy:
    """The settings stored for the vault `key` names; all unset when there
    is no row, or no such vault."""
    with auth_db.reading() as conn:
        return _read_locked(conn, key)


def lately_read_review_period(auth_db: AccountsStore, key: str) -> int | None:
    """The vault's review period, for every search: a change made by another
    process counts after `_SECONDS_KEPT` at the latest."""
    # What is read while another thread changes it goes with the ones it forgets.
    kept = auth_db.review_periods
    read_at, days = kept.get(key, (-math.inf, None))
    now = time.monotonic()
    if now - read_at > _SECONDS_KEPT:
        days = get_vault_policy(auth_db, key).review_period_days
        kept[key] = (now, days)
    return days


def set_vault_policy(auth_db: AccountsStore, key: str, policy: VaultPolicy) -> None:
    """Store `policy` as the settings for the vault under `key`, replacing
    what was there. Raises `ValueError` for a default access above `write`
    or a review period under a day -- the database refuses them too, but
    this names the problem before it gets that far -- and `NotFoundError`
    for a key no vault has."""
    with auth_db.writing() as conn:
        _store_locked(conn, key, policy)
        auth_db.after_commit(auth_db.forget_review_periods)


def set_access_without_rule(
    auth_db: AccountsStore, key: str, level: AccessRole | None
) -> VaultPolicy:
    """Change only the vault's default access (`None` goes back to the
    instance default), keeping its review period. Same refusals as
    `set_vault_policy`. Returns the settings now stored: vault
    owners set this one, maintainers the other."""
    with auth_db.writing() as conn:
        policy = _read_locked(conn, key).model_copy(
            update={"access_without_rule": level}
        )
        _store_locked(conn, key, policy)
        auth_db.after_commit(auth_db.forget_review_periods)
    return policy


def set_review_period(
    auth_db: AccountsStore, key: str, days: int | None
) -> VaultPolicy:
    """Change only the vault's review period (`None` goes back to the
    instance default), keeping its default access. Returns the settings now
    stored."""
    with auth_db.writing() as conn:
        policy = _read_locked(conn, key).model_copy(update={"review_period_days": days})
        _store_locked(conn, key, policy)
        auth_db.after_commit(auth_db.forget_review_periods)
    return policy


def warn_if_variable_shadows_main_default(
    auth_db: AccountsStore, main: VaultConfig
) -> None:
    """Log one warning when `CEREBRUM_MAIN_VAULT_ACCESS` gives the main vault
    a wider default than the one an owner saved in the app. Before the
    variable won over a saved default, the saved one applied, so an upgrade
    widens access for accounts without a rule until the variable is removed
    or lowered. Run at startup, once the vault's row exists."""
    variable = main_access_lock()
    stored = get_vault_policy(auth_db, rule_key(main)).access_without_rule
    if variable is None or stored is None:
        return
    in_force = default_level(main, stored)
    if at_least(in_force, stored) and in_force != stored:
        logger.warning(
            "%s is set to %r, which is wider than the %r default saved for "
            "the main vault in the app: the variable wins, so the saved "
            "default is shadowed and accounts without a rule get %r until "
            "the variable is removed or lowered",
            variable,
            in_force,
            stored,
            in_force,
        )
