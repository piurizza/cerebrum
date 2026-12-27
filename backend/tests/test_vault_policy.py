"""The stored per-vault policy (KTD18): read and written by rule key, kept
under the vault's id, a default access that stops at write (R5)."""

from __future__ import annotations

import sqlite3
from typing import get_args

import pytest
from pydantic import ValidationError

from cerebrum.accounts.service import NotFoundError
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.accounts.vault_policy import (
    VaultPolicy,
    get_vault_policy,
    set_vault_policy,
)
from cerebrum.auth_db import AccountsStore
from cerebrum.settings import DEFAULT_ACCESS_CAP, ROLE_LADDER, DefaultAccessRole
from tests.accounts_sql import run
from tests.vault_rows import vault_id


def test_a_vault_with_no_row_has_nothing_set(auth_db: AccountsStore) -> None:
    assert get_vault_policy(auth_db, "hr") == VaultPolicy()


def test_settings_round_trip_and_replace_what_was_there(
    auth_db: AccountsStore,
) -> None:
    vault_id(auth_db, MAIN_VAULT_KEY)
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
    count = run(auth_db, "SELECT COUNT(*) FROM vault_policy").fetchone()[0]
    assert count == 1


@pytest.mark.parametrize("access", ["maintainer", "owner"])
def test_a_default_access_above_write_is_refused(
    auth_db: AccountsStore, access: str
) -> None:
    # The model refuses it too; `model_construct` skips that, to reach the
    # store's own check.
    with pytest.raises(ValidationError):
        VaultPolicy(access_without_rule=access)  # type: ignore[arg-type]
    unchecked = VaultPolicy.model_construct(access_without_rule=access)
    with pytest.raises(ValueError, match="at most"):
        set_vault_policy(auth_db, "hr", unchecked)

    assert get_vault_policy(auth_db, "hr") == VaultPolicy()


def test_the_sql_check_allows_exactly_the_defaults_python_defines(
    auth_db: AccountsStore,
) -> None:
    """`DefaultAccessRole` is the one definition; `auth_schema.sql` repeats
    it in a CHECK, and the two must not drift apart."""
    accepted = []
    probe = vault_id(auth_db, "probe")
    for level in ROLE_LADDER:
        try:
            with auth_db.writing() as conn:
                conn.execute(
                    "INSERT INTO vault_policy (vault_id, access_without_rule)"
                    " VALUES (?, ?)",
                    (probe, level),
                )
                conn.execute("DELETE FROM vault_policy")
        except sqlite3.IntegrityError:
            continue
        accepted.append(level)

    assert accepted == list(get_args(DefaultAccessRole))
    # The cap is the top rung of what a default may be.
    assert accepted[-1] == DEFAULT_ACCESS_CAP


@pytest.mark.parametrize("days", [0, -3])
def test_a_review_period_under_a_day_is_refused(
    auth_db: AccountsStore, days: int
) -> None:
    with pytest.raises(ValueError, match="one day"):
        set_vault_policy(auth_db, "hr", VaultPolicy(review_period_days=days))


def test_settings_for_a_vault_nobody_has_are_refused(
    auth_db: AccountsStore,
) -> None:
    with pytest.raises(NotFoundError):
        set_vault_policy(auth_db, "ghost", VaultPolicy(review_period_days=3))

    assert get_vault_policy(auth_db, "ghost") == VaultPolicy()
