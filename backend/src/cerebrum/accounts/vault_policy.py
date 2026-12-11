from __future__ import annotations

import sqlite3

from pydantic import BaseModel

from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import AccessRole


class VaultPolicy(BaseModel):
    """An admin's settings for one vault, stored in `vault_settings` under
    the vault's `rule_key` (KTD18). A field left `None` falls back to the
    instance default.

    `access_without_rule` is what an account without a rule may do in the
    vault. It stops at `write` (R5): a vault never hands out maintainer or
    owner by default."""

    access_without_rule: AccessRole | None = None
    review_period_days: int | None = None


_DEFAULT_ACCESS_CHOICES = ("none", "read", "propose", "write")


def get_vault_policy(auth_db: sqlite3.Connection, key: str) -> VaultPolicy:
    """The settings stored for the vault under `key`; all unset when there
    is no row."""
    # Locked even though it's a single read -- see `auth_db.py`'s
    # `auth_write_lock` docstring.
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT access_without_rule, review_period_days FROM vault_settings"
            " WHERE vault_name = ?",
            (key,),
        ).fetchone()
    if row is None:
        return VaultPolicy()
    return VaultPolicy(
        access_without_rule=row["access_without_rule"],
        review_period_days=row["review_period_days"],
    )


def set_vault_policy(
    auth_db: sqlite3.Connection, key: str, policy: VaultPolicy
) -> None:
    """Store `policy` as the settings for the vault under `key`, replacing
    what was there. Raises `ValueError` for a default access above `write`
    or a review period under a day -- the database refuses them too, but
    this names the problem before it gets that far."""
    if (
        policy.access_without_rule is not None
        and policy.access_without_rule not in _DEFAULT_ACCESS_CHOICES
    ):
        raise ValueError(
            "a vault's default access is none, read, propose or write at most, "
            f"not {policy.access_without_rule}"
        )
    if policy.review_period_days is not None and policy.review_period_days < 1:
        raise ValueError("the review period is at least one day")
    with auth_write_lock, auth_db:
        auth_db.execute(
            "INSERT INTO vault_settings"
            " (vault_name, access_without_rule, review_period_days)"
            " VALUES (?, ?, ?)"
            " ON CONFLICT (vault_name) DO UPDATE SET"
            " access_without_rule = excluded.access_without_rule,"
            " review_period_days = excluded.review_period_days",
            (key, policy.access_without_rule, policy.review_period_days),
        )
