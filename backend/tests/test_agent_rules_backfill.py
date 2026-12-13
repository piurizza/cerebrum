"""A vault's default access applies to people only, so an agent that reached
a vault through a default before the upgrade needs a rule of its own: the
backfill gives it one equal to what it had, and nothing more (decision 3; no
agent loses what it had), once per vault that existed then, the first time
the vault is served."""

from __future__ import annotations

import sqlite3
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
from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.settings import VaultConfig
from tests import test_runtime_vaults as runtime_vaults
from tests.test_runtime_vaults import _create, _wait_status
from tests.test_vault_routes import vault_config
from tests.vault_rows import add_rule, set_default, vault_id

_ADMIN = 1
_PERSON = 2
_AGENT = 3
_OTHER_AGENT = 4

_NOW = datetime.now(UTC).isoformat()

# The fixtures of vaults created in the running app (U10), reused here.
vaults_dir = runtime_vaults.vaults_dir
admin = runtime_vaults.admin
_MAIN = vault_config(is_default=True, access_without_rule="write")
_WORK = vault_config("work")


@pytest.fixture
def accounts(auth_db: sqlite3.Connection) -> sqlite3.Connection:
    for user_id, username, password_hash, is_admin in [
        (_ADMIN, "admin", "x", 1),
        (_PERSON, "member", "x", 0),
        (_AGENT, "bot", NO_PASSWORD_HASH, 0),
        (_OTHER_AGENT, "bot-2", NO_PASSWORD_HASH, 0),
    ]:
        with auth_db:
            auth_db.execute(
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


def _rules(auth_db: sqlite3.Connection) -> list[tuple[int, str, str]]:
    rows = auth_db.execute(
        "SELECT vault_rules.user_id, vaults.key, vault_rules.role FROM vault_rules"
        " JOIN vaults ON vaults.id = vault_rules.vault_id"
        " ORDER BY vault_rules.user_id, vaults.key"
    )
    return [(row["user_id"], row["key"], row["role"]) for row in rows]


def _before(auth_db: sqlite3.Connection, vault: VaultConfig) -> str | None:
    """What an agent without a rule reached before the change: the vault's
    default, stored or configured, capped at write."""
    stored = auth_db.execute(
        "SELECT access_without_rule FROM vault_policy"
        " JOIN vaults ON vaults.id = vault_policy.vault_id WHERE vaults.key = ?",
        (rule_key(vault),),
    ).fetchone()
    level = (stored[0] if stored else None) or vault.access_without_rule
    return None if level == "none" else str(level)


def test_an_agent_without_a_rule_keeps_the_access_its_vault_default_gave_it(
    accounts: sqlite3.Connection,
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
    accounts: sqlite3.Connection,
) -> None:
    read_main = vault_config(is_default=True, access_without_rule="read")
    work = vault_id(accounts, "work")
    with accounts:
        accounts.execute(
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
    accounts: sqlite3.Connection,
) -> None:
    add_rule(accounts, _AGENT, MAIN_VAULT_KEY, "none")
    add_rule(accounts, _OTHER_AGENT, MAIN_VAULT_KEY, "read")

    backfill_agent_rules(accounts, [_MAIN])

    assert _rules(accounts) == [
        (_AGENT, MAIN_VAULT_KEY, "none"),
        (_OTHER_AGENT, MAIN_VAULT_KEY, "read"),
    ]


def test_people_and_admins_get_no_rule(accounts: sqlite3.Connection) -> None:
    with accounts:
        accounts.execute(
            "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
            " VALUES ('https://idp.example', 's', ?, ?)",
            (_OTHER_AGENT, "2026-01-01T00:00:00"),
        )
        accounts.execute(
            "UPDATE users SET kind = 'person' WHERE id = ?", (_OTHER_AGENT,)
        )
        accounts.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (_AGENT,))

    backfill_agent_rules(accounts, [_MAIN])

    # The provider account is a person, and the admin flag beats any rule.
    assert _rules(accounts) == []
    assert vault_role(accounts, str(_PERSON), _MAIN) == "write"


def test_it_runs_once(accounts: sqlite3.Connection) -> None:
    assert backfill_agent_rules(accounts, [_MAIN]) == 2
    with accounts:
        accounts.execute("DELETE FROM vault_rules WHERE user_id = ?", (_AGENT,))

    # An admin removing an agent's rule later means what it says.
    assert backfill_agent_rules(accounts, [_MAIN]) == 0
    assert _rules(accounts) == [(_OTHER_AGENT, MAIN_VAULT_KEY, "write")]
    assert vault_role(accounts, str(_AGENT), _MAIN) is None
    marker = accounts.execute("SELECT name FROM startup_backfills").fetchall()
    assert [row["name"] for row in marker] == [AGENT_RULES_BACKFILL]


def test_a_database_without_agents_is_marked_done_too(
    auth_db: sqlite3.Connection,
) -> None:
    assert backfill_agent_rules(auth_db, [_MAIN]) == 0

    assert auth_db.execute("SELECT name FROM startup_backfills").fetchall()
    assert list_vault_rules(auth_db, "default") == []


def _add_runtime_vault(
    auth_db: sqlite3.Connection, name: str, default: str, *, removed: bool
) -> VaultConfig:
    """A runtime vault's row with a stored default; its config."""
    with auth_db:
        cursor = auth_db.execute(
            "INSERT INTO vaults (key, source, created_at, removed_at)"
            " VALUES (?, 'runtime', ?, ?)",
            (name, _NOW, _NOW if removed else None),
        )
        auth_db.execute(
            "INSERT INTO vault_policy (vault_id, access_without_rule) VALUES (?, ?)",
            (cursor.lastrowid, default),
        )
    return vault_config(name)


def test_a_vault_not_served_at_the_first_start_gets_its_rules_when_it_is(
    accounts: sqlite3.Connection,
) -> None:
    # `work` existed before the upgrade, but the first start left it out of
    # the settings.
    set_default(accounts, "work", "read")
    assert backfill_agent_rules(accounts, [_MAIN]) == 2
    assert vault_role(accounts, str(_AGENT), _WORK) is None

    assert backfill_agent_rules(accounts, [_MAIN, _WORK]) == 2

    assert vault_role(accounts, str(_AGENT), _WORK) == "read"
    with accounts:
        accounts.execute("DELETE FROM vault_rules WHERE user_id = ?", (_AGENT,))
    assert backfill_agent_rules(accounts, [_MAIN, _WORK]) == 0
    assert vault_role(accounts, str(_AGENT), _WORK) is None


def test_a_removed_vault_gets_its_rules_when_it_is_restored(
    accounts: sqlite3.Connection,
) -> None:
    archive = _add_runtime_vault(accounts, "archive", "write", removed=True)
    assert backfill_agent_rules(accounts, [_MAIN]) == 2

    with accounts:
        accounts.execute("UPDATE vaults SET removed_at = NULL WHERE key = 'archive'")
    assert backfill_agent_rules(accounts, [archive]) == 2

    assert vault_role(accounts, str(_AGENT), archive) == "write"
    assert vault_role(accounts, str(_OTHER_AGENT), archive) == "write"


def test_a_vault_made_after_the_first_start_gets_no_rules(
    accounts: sqlite3.Connection,
) -> None:
    assert backfill_agent_rules(accounts, [_MAIN]) == 2
    later = _add_runtime_vault(accounts, "later", "write", removed=False)

    assert backfill_agent_rules(accounts, [_MAIN, later]) == 0

    assert vault_role(accounts, str(_AGENT), later) is None
    assert vault_role(accounts, str(_PERSON), later) == "write"


@pytest.fixture
def agent_before_the_upgrade(vault: Path) -> None:
    """An accounts database holding an agent with no rule at all, as an
    admin removing its main-vault rule leaves it. Request it before
    `client`, so it exists when the server starts."""
    conn = connect_auth_db(vault / ".cerebrum" / "auth.sqlite3")
    with conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at, kind)"
            " VALUES (?, 'old-bot', ?, ?, 'agent')",
            (_AGENT, NO_PASSWORD_HASH, datetime.now(UTC).isoformat()),
        )
    conn.close()


def test_server_startup_gives_an_existing_agent_its_rule_once(
    agent_before_the_upgrade: None, client: TestClient
) -> None:
    del agent_before_the_upgrade
    auth_db: sqlite3.Connection = client.app.state.auth_db

    assert _rules(auth_db) == [(_AGENT, MAIN_VAULT_KEY, "write")]
    marker = auth_db.execute("SELECT name FROM startup_backfills").fetchall()
    assert [row["name"] for row in marker] == [AGENT_RULES_BACKFILL]


def test_restoring_a_vault_removed_before_the_upgrade_gives_agents_their_rules(
    admin: TestClient,
) -> None:
    _create(admin, "support")
    _wait_status(admin, "support", "ready")
    assert admin.delete("/api/vaults/support").status_code == 204
    auth_db: sqlite3.Connection = admin.app.state.auth_db
    # As if `support` had been removed before this version first started:
    # its agents reached it through its default, and are owed a rule.
    support_id = _removed_vault_id(auth_db, "support")
    with auth_db:
        auth_db.execute(
            "INSERT INTO agent_rules_owed (vault_id) VALUES (?)", (support_id,)
        )
        auth_db.execute(
            "INSERT INTO vault_policy (vault_id, access_without_rule)"
            " VALUES (?, 'write')",
            (support_id,),
        )
        auth_db.execute(
            "INSERT INTO users (id, username, password_hash, created_at, kind)"
            " VALUES (?, 'old-bot', ?, ?, 'agent')",
            (_AGENT + 100, NO_PASSWORD_HASH, _NOW),
        )

    assert admin.post("/api/vaults/support/restore").status_code == 200

    assert (_AGENT + 100, "support", "write") in _rules(auth_db)
    assert auth_db.execute("SELECT vault_id FROM agent_rules_owed").fetchall() == []


def _removed_vault_id(auth_db: sqlite3.Connection, name: str) -> int:
    row = auth_db.execute(
        "SELECT id FROM vaults WHERE key = ? AND removed_at IS NOT NULL", (name,)
    ).fetchone()
    return int(row["id"])
