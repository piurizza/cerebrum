from __future__ import annotations

import sqlite3
from typing import get_args

from pydantic import BaseModel

from cerebrum.accounts.vault_identity import require_vault_id, vault_id_for_key
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import AccessRole, DefaultAccessRole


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


_DEFAULT_ACCESS_CHOICES: tuple[str, ...] = get_args(DefaultAccessRole)


def _read_locked(auth_db: sqlite3.Connection, key: str) -> VaultPolicy:
    """The stored settings; the caller holds `auth_write_lock`."""
    vault_id = vault_id_for_key(auth_db, key)
    row = auth_db.execute(
        "SELECT access_without_rule, review_period_days FROM vault_policy"
        " WHERE vault_id = ?",
        (vault_id,),
    ).fetchone()
    if row is None:
        return VaultPolicy()
    return VaultPolicy(
        access_without_rule=row["access_without_rule"],
        review_period_days=row["review_period_days"],
    )


def _store_locked(auth_db: sqlite3.Connection, key: str, policy: VaultPolicy) -> None:
    """Replace the stored settings; the caller holds `auth_write_lock` and
    the transaction."""
    _check_default_access(policy.access_without_rule)
    _check_review_period(policy.review_period_days)
    auth_db.execute(
        "INSERT INTO vault_policy"
        " (vault_id, access_without_rule, review_period_days)"
        " VALUES (?, ?, ?)"
        " ON CONFLICT (vault_id) DO UPDATE SET"
        " access_without_rule = excluded.access_without_rule,"
        " review_period_days = excluded.review_period_days",
        (
            require_vault_id(auth_db, key),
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


def get_vault_policy(auth_db: sqlite3.Connection, key: str) -> VaultPolicy:
    """The settings stored for the vault `key` names; all unset when there
    is no row, or no such vault."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        return _read_locked(auth_db, key)


def set_vault_policy(
    auth_db: sqlite3.Connection, key: str, policy: VaultPolicy
) -> None:
    """Store `policy` as the settings for the vault under `key`, replacing
    what was there. Raises `ValueError` for a default access above `write`
    or a review period under a day -- the database refuses them too, but
    this names the problem before it gets that far -- and `NotFoundError`
    for a key no vault has."""
    with auth_write_lock, auth_db:
        _store_locked(auth_db, key, policy)


def set_access_without_rule(
    auth_db: sqlite3.Connection, key: str, level: AccessRole | None
) -> VaultPolicy:
    """Change only the vault's default access (`None` goes back to the
    instance default), keeping its review period. Same refusals as
    `set_vault_policy`. Returns the settings now stored: vault owners set
    this one, maintainers the other."""
    with auth_write_lock, auth_db:
        policy = _read_locked(auth_db, key).model_copy(
            update={"access_without_rule": level}
        )
        _store_locked(auth_db, key, policy)
    return policy


def set_review_period(
    auth_db: sqlite3.Connection, key: str, days: int | None
) -> VaultPolicy:
    """Change only the vault's review period (`None` goes back to the
    instance default), keeping its default access. Returns the settings now
    stored."""
    with auth_write_lock, auth_db:
        policy = _read_locked(auth_db, key).model_copy(
            update={"review_period_days": days}
        )
        _store_locked(auth_db, key, policy)
    return policy
