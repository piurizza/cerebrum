"""A vault's default access applies to people only, so an agent that reached
a vault through a default before the upgrade needs a rule of its own: the
one-time backfill at startup gives it one equal to what it had, and nothing
more (decision 3; no agent loses what it had)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.service import NO_PASSWORD_HASH
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY, rule_key, vault_role
from cerebrum.accounts.vault_identity import reconcile_vaults
from cerebrum.accounts.vault_rules import (
    AGENT_RULES_BACKFILL,
    backfill_agent_rules,
    list_vault_rules,
)
from cerebrum.auth_db import AccountsStore
from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.settings import VaultConfig
from tests.accounts_sql import run
from tests.test_vault_routes import vault_config
from tests.vault_rows import add_rule, vault_id

_ADMIN = 1
_PERSON = 2
_AGENT = 3
_OTHER_AGENT = 4

_NOW = datetime.now(UTC).isoformat()
_MAIN = vault_config(is_default=True, access_without_rule="write")
_WORK = vault_config("work")


@pytest.fixture
def accounts(auth_db: AccountsStore) -> AccountsStore:
    for user_id, username, password_hash, is_admin in [
        (_ADMIN, "admin", "x", 1),
        (_PERSON, "member", "x", 0),
        (_AGENT, "bot", NO_PASSWORD_HASH, 0),
        (_OTHER_AGENT, "bot-2", NO_PASSWORD_HASH, 0),
    ]:
        with auth_db.writing() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, is_admin, created_at,"
                " kind) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    username,
                    password_hash,
                    is_admin,
                    _NOW,
                    "agent" if password_hash == NO_PASSWORD_HASH else "person",
                ),
            )
    # What the server does before the backfill: every served vault has a row.
    reconcile_vaults(auth_db, [_MAIN, _WORK])
    return auth_db


def _rules(auth_db: AccountsStore) -> list[tuple[int, str, str]]:
    rows = run(
        auth_db,
        "SELECT vault_rules.user_id, vaults.key, vault_rules.role FROM vault_rules"
        " JOIN vaults ON vaults.id = vault_rules.vault_id"
        " ORDER BY vault_rules.user_id, vaults.key",
    )
    return [(row["user_id"], row["key"], row["role"]) for row in rows]


def _before(auth_db: AccountsStore, vault: VaultConfig) -> str | None:
    """What an agent without a rule reached before the change: the vault's
    default, stored or configured, capped at write."""
    stored = run(
        auth_db,
        "SELECT access_without_rule FROM vault_policy"
        " JOIN vaults ON vaults.id = vault_policy.vault_id WHERE vaults.key = ?",
        (rule_key(vault),),
    ).fetchone()
    level = (stored[0] if stored else None) or vault.access_without_rule
    return None if level == "none" else str(level)


def test_an_agent_without_a_rule_keeps_the_access_its_vault_default_gave_it(
    accounts: AccountsStore,
) -> None:
    before = _before(accounts, _MAIN)
    assert before == "write"

    written = backfill_agent_rules(accounts, [_MAIN, _WORK])

    assert written == 2
    assert _rules(accounts) == [
        (_AGENT, MAIN_VAULT_KEY, "write"),
        (_OTHER_AGENT, MAIN_VAULT_KEY, "write"),
    ]
    assert vault_role(accounts, str(_AGENT), _MAIN) == before
    assert vault_role(accounts, str(_AGENT), _WORK) is None


def test_the_rule_equals_the_default_the_agent_had(
    accounts: AccountsStore,
) -> None:
    read_main = vault_config(is_default=True, access_without_rule="read")
    work = vault_id(accounts, "work")
    with accounts.writing() as conn:
        conn.execute(
            "INSERT INTO vault_policy (vault_id, access_without_rule)"
            " VALUES (?, 'propose')",
            (work,),
        )

    backfill_agent_rules(accounts, [read_main, _WORK])

    assert _rules(accounts) == [
        (_AGENT, MAIN_VAULT_KEY, "read"),
        (_AGENT, "work", "propose"),
        (_OTHER_AGENT, MAIN_VAULT_KEY, "read"),
        (_OTHER_AGENT, "work", "propose"),
    ]
    assert vault_role(accounts, str(_AGENT), read_main) == "read"
    assert vault_role(accounts, str(_AGENT), _WORK) == "propose"


def test_an_agent_that_already_has_a_rule_keeps_it(
    accounts: AccountsStore,
) -> None:
    add_rule(accounts, _AGENT, MAIN_VAULT_KEY, "none")
    add_rule(accounts, _OTHER_AGENT, MAIN_VAULT_KEY, "read")

    backfill_agent_rules(accounts, [_MAIN])

    assert _rules(accounts) == [
        (_AGENT, MAIN_VAULT_KEY, "none"),
        (_OTHER_AGENT, MAIN_VAULT_KEY, "read"),
    ]


def test_people_and_admins_get_no_rule(accounts: AccountsStore) -> None:
    with accounts.writing() as conn:
        conn.execute(
            "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
            " VALUES ('https://idp.example', 's', ?, ?)",
            (_OTHER_AGENT, "2026-01-01T00:00:00"),
        )
        conn.execute("UPDATE users SET kind = 'person' WHERE id = ?", (_OTHER_AGENT,))
        conn.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (_AGENT,))

    backfill_agent_rules(accounts, [_MAIN])

    # The provider account is a person, and the admin flag beats any rule.
    assert _rules(accounts) == []
    assert vault_role(accounts, str(_PERSON), _MAIN) == "write"


def test_it_runs_once(accounts: AccountsStore) -> None:
    assert backfill_agent_rules(accounts, [_MAIN]) == 2
    with accounts.writing() as conn:
        conn.execute("DELETE FROM vault_rules WHERE user_id = ?", (_AGENT,))

    # An admin removing an agent's rule later means what it says.
    assert backfill_agent_rules(accounts, [_MAIN]) == 0
    assert _rules(accounts) == [(_OTHER_AGENT, MAIN_VAULT_KEY, "write")]
    assert vault_role(accounts, str(_AGENT), _MAIN) is None
    marker = run(accounts, "SELECT name FROM startup_backfills").fetchall()
    assert [row["name"] for row in marker] == [AGENT_RULES_BACKFILL]


def test_a_database_without_agents_is_marked_done_too(
    auth_db: AccountsStore,
) -> None:
    assert backfill_agent_rules(auth_db, [_MAIN]) == 0

    assert run(auth_db, "SELECT name FROM startup_backfills").fetchall()
    assert list_vault_rules(auth_db, "default") == []


@pytest.fixture
def agent_before_the_upgrade(vault: Path) -> None:
    """An accounts database holding an agent with no rule at all, as an
    admin removing its main-vault rule leaves it. Request it before
    `client`, so it exists when the server starts."""
    conn = connect_auth_db(vault / ".cerebrum" / "auth.sqlite3")
    run(
        conn,
        "INSERT INTO users (id, username, password_hash, created_at, kind)"
        " VALUES (?, 'old-bot', ?, ?, 'agent')",
        (_AGENT, NO_PASSWORD_HASH, datetime.now(UTC).isoformat()),
    )
    conn.close()


def test_server_startup_gives_an_existing_agent_its_rule_once(
    agent_before_the_upgrade: None, client: TestClient
) -> None:
    del agent_before_the_upgrade
    auth_db: AccountsStore = client.app.state.auth_db

    assert _rules(auth_db) == [(_AGENT, MAIN_VAULT_KEY, "write")]
    marker = run(auth_db, "SELECT name FROM startup_backfills").fetchall()
    assert [row["name"] for row in marker] == [AGENT_RULES_BACKFILL]
