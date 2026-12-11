"""The stored per-vault settings (KTD18): read and written by rule key, a
default access that stops at write (R5)."""

from __future__ import annotations

import sqlite3

import pytest

from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.accounts.vault_policy import (
    VaultPolicy,
    get_vault_policy,
    set_vault_policy,
)


def test_a_vault_with_no_row_has_nothing_set(auth_db: sqlite3.Connection) -> None:
    assert get_vault_policy(auth_db, "hr") == VaultPolicy()


def test_settings_round_trip_and_replace_what_was_there(
    auth_db: sqlite3.Connection,
) -> None:
    set_vault_policy(
        auth_db, MAIN_VAULT_KEY, VaultPolicy(access_without_rule="propose")
    )
    assert get_vault_policy(auth_db, MAIN_VAULT_KEY) == VaultPolicy(
        access_without_rule="propose"
    )

    set_vault_policy(auth_db, MAIN_VAULT_KEY, VaultPolicy(review_period_days=14))

    assert get_vault_policy(auth_db, MAIN_VAULT_KEY) == VaultPolicy(
        review_period_days=14
    )
    assert get_vault_policy(auth_db, "hr") == VaultPolicy()
    count = auth_db.execute("SELECT COUNT(*) FROM vault_settings").fetchone()[0]
    assert count == 1


@pytest.mark.parametrize("access", ["maintainer", "owner"])
def test_a_default_access_above_write_is_refused(
    auth_db: sqlite3.Connection, access: str
) -> None:
    with pytest.raises(ValueError, match="at most"):
        set_vault_policy(
            auth_db,
            "hr",
            VaultPolicy(access_without_rule=access),  # type: ignore[arg-type]
        )

    assert get_vault_policy(auth_db, "hr") == VaultPolicy()


@pytest.mark.parametrize("days", [0, -3])
def test_a_review_period_under_a_day_is_refused(
    auth_db: sqlite3.Connection, days: int
) -> None:
    with pytest.raises(ValueError, match="one day"):
        set_vault_policy(auth_db, "hr", VaultPolicy(review_period_days=days))
