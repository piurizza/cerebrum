"""The accounts-database steps behind the vault role ladder, vault identity,
the kind and responsible person of every account, and per-vault policy: a
database from the previous release upgrades in place, keeps what it holds,
and every existing token keeps working (R5, R9, KTD7, KTD18, KTD21, KTD22)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from cerebrum.accounts.tokens import api_token_hash
from cerebrum.auth import verify_credential
from cerebrum.auth_db import AccountsStore, connect
from tests.accounts_sql import run
from tests.test_auth_db import _V0_6_0_SCHEMA
from tests.vault_rows import add_rule, vault_id

# The tables the new steps touch, as the previous release (user_version 1)
# left them: v0.6.0's `users` and `api_tokens`, plus the two token columns
# step 1 added. Everything else comes from auth_schema.sql's IF NOT EXISTS.
_PREVIOUS_RELEASE_SCHEMA = (
    _V0_6_0_SCHEMA.split("INSERT INTO", maxsplit=1)[0]
    + """
ALTER TABLE api_tokens ADD COLUMN read_only INTEGER NOT NULL DEFAULT 0;
ALTER TABLE api_tokens ADD COLUMN created_by INTEGER REFERENCES users(id);
"""
    + """
CREATE TABLE oidc_identities (
    issuer       TEXT NOT NULL,
    subject      TEXT NOT NULL,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    display_name TEXT,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (issuer, subject)
);
CREATE TABLE vault_rules (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    vault_name TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('read', 'write', 'none')),
    UNIQUE (user_id, vault_name)
);
CREATE TABLE runtime_vaults (
    name       TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    created_by TEXT,
    removed_at TEXT
);
PRAGMA user_version = 1;
"""
)

_NO_PASSWORD = "!no-password"
_THEN = "2026-01-01T00:00:00"

# Ids in the seeded database.
_ADMIN_1 = 1  # the first admin, signs in with a password
_ADMIN_2 = 2  # a second admin
_LATEST = 5  # the accounts database version
_MEMBER = 3  # a person with a password
_AGENT_MINTED_LATE_BY_1 = 4  # tokens by admin 2 (earlier), then admin 1
_AGENT_NO_CREATOR = 5  # its only token has no created_by
_AGENT_CREATOR_INACTIVE = 6  # its token was minted by a deactivated admin
_SSO_PERSON = 7  # no password, but an identity at a provider: not an agent
_ADMIN_3_INACTIVE = 8


def _db_path(vault: Path) -> Path:
    return vault / ".cerebrum" / "auth.sqlite3"


def _write_previous_release_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(db_path)
    raw.executescript(_PREVIOUS_RELEASE_SCHEMA)
    users = [
        ("admin-1", "hash", 1, 1),
        ("admin-2", "hash", 1, 1),
        ("member", "hash", 0, 1),
        ("agent-late", _NO_PASSWORD, 0, 1),
        ("agent-orphan", _NO_PASSWORD, 0, 1),
        ("agent-inactive-creator", _NO_PASSWORD, 0, 1),
        ("sso-person", _NO_PASSWORD, 0, 1),
        ("admin-3-inactive", "hash", 1, 0),
    ]
    raw.executemany(
        "INSERT INTO users (username, password_hash, is_admin, is_active, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [(*user, _THEN) for user in users],
    )
    raw.execute(
        "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
        " VALUES ('https://idp.example', 'sub-1', ?, ?)",
        (_SSO_PERSON, _THEN),
    )
    tokens = [
        # (owner, name, plaintext, created_by, created_at)
        (_AGENT_MINTED_LATE_BY_1, "second", "ag_cbm_pat_b", _ADMIN_1, "2026-03-01"),
        (_AGENT_MINTED_LATE_BY_1, "first", "ag_cbm_pat_a", _ADMIN_2, "2026-02-01"),
        (_AGENT_NO_CREATOR, "legacy", "cbm_pat_legacy", None, "2026-02-01"),
        (_AGENT_CREATOR_INACTIVE, "t", "ag_cbm_pat_c", _ADMIN_3_INACTIVE, "2026-02-01"),
        (_MEMBER, "mine", "cbm_pat_member", None, "2026-02-01"),
    ]
    raw.executemany(
        "INSERT INTO api_tokens (user_id, name, token_hash, created_at, created_by)"
        " VALUES (?, ?, ?, ?, ?)",
        [
            (owner, name, api_token_hash(plain), at, creator)
            for owner, name, plain, creator, at in tokens
        ],
    )
    raw.executemany(
        "INSERT INTO vault_rules (user_id, vault_name, role) VALUES (?, ?, ?)",
        [
            (_MEMBER, "@main", "none"),
            (_MEMBER, "hr", "read"),
            (_AGENT_MINTED_LATE_BY_1, "hr", "write"),
            (_MEMBER, "support", "write"),
            (_AGENT_MINTED_LATE_BY_1, "archive", "read"),
            (_ADMIN_2, "left-the-config", "none"),
        ],
    )
    raw.executemany(
        "INSERT INTO runtime_vaults (name, created_at, created_by, removed_at)"
        " VALUES (?, ?, ?, ?)",
        [
            # Live, made by an admin who still exists.
            ("support", "2026-04-01T00:00:00+00:00", "admin-2", None),
            # Removed, its rules kept, made by an account that is gone.
            ("archive", "2026-03-01T00:00:00+00:00", "gone-user", "2026-05-01"),
            # No rules at all, but still a vault.
            ("empty", "2026-06-01T00:00:00+00:00", "admin-1", None),
        ],
    )
    raw.commit()
    raw.close()


def _responsible(conn: AccountsStore) -> dict[str, int | None]:
    rows = run(conn, "SELECT username, responsible_user_id FROM users")
    return {row["username"]: row["responsible_user_id"] for row in rows}


def _user_version(conn: AccountsStore) -> int:
    return int(run(conn, "PRAGMA user_version").fetchone()[0])


def _rule_rows(conn: AccountsStore) -> list[tuple[int, str, str]]:
    rows = run(
        conn,
        "SELECT vault_rules.user_id, vaults.key, vault_rules.role FROM vault_rules"
        " JOIN vaults ON vaults.id = vault_rules.vault_id ORDER BY vault_rules.rowid",
    )
    return [tuple(row) for row in rows]  # type: ignore[misc]


def test_rules_keep_their_roles_through_the_upgrade(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        assert _rule_rows(conn) == [
            (_MEMBER, "@main", "none"),
            (_MEMBER, "hr", "read"),
            (_AGENT_MINTED_LATE_BY_1, "hr", "write"),
            (_MEMBER, "support", "write"),
            (_AGENT_MINTED_LATE_BY_1, "archive", "read"),
            (_ADMIN_2, "left-the-config", "none"),
        ]
    finally:
        conn.close()


def test_every_name_the_old_database_knew_becomes_a_vault(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        rows = run(
            conn,
            "SELECT key, source, created_at, created_by, removed_at, last_root,"
            " last_seen_at, absent_since FROM vaults ORDER BY key",
        ).fetchall()
        by_key = {row["key"]: row for row in rows}
        assert sorted(by_key) == [
            "@main",
            "archive",
            "empty",
            "hr",
            "left-the-config",
            "support",
        ]
        # The main vault's reserved key; every other name with a rule and no
        # runtime row is an env vault.
        assert by_key["@main"]["source"] == "main"
        assert by_key["hr"]["source"] == "env"
        assert by_key["left-the-config"]["source"] == "env"
        # Runtime vaults keep their dates, their removal and their creator
        # (the username, as an id when that account exists).
        support = by_key["support"]
        assert support["source"] == "runtime"
        assert support["created_at"] == "2026-04-01T00:00:00+00:00"
        assert support["created_by"] == _ADMIN_2
        assert support["removed_at"] is None
        archive = by_key["archive"]
        assert (archive["source"], archive["removed_at"]) == ("runtime", "2026-05-01")
        assert archive["created_by"] is None
        assert by_key["empty"]["created_by"] == _ADMIN_1
        # No folder is known yet for a main or env vault: the first start
        # fills it in, and a vault never seen absent is never a new one.
        for key in ("@main", "hr", "left-the-config"):
            assert (by_key[key]["last_root"], by_key[key]["absent_since"]) == (
                None,
                None,
            )
        assert (
            run(
                conn, "SELECT 1 FROM sqlite_master WHERE name = 'runtime_vaults'"
            ).fetchone()
            is None
        )
    finally:
        conn.close()


def test_the_upgraded_rules_table_takes_the_whole_ladder(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    try:
        for index, role in enumerate(
            ("none", "read", "propose", "write", "maintainer", "owner")
        ):
            add_rule(conn, _ADMIN_2, f"vault-{index}", role)
        hr = vault_id(conn, "hr")
        with pytest.raises(sqlite3.IntegrityError):
            run(
                conn,
                "INSERT INTO vault_rules (vault_id, user_id, role)"
                " VALUES (?, ?, 'superuser')",
                (hr, _ADMIN_2),
            )
        # The rebuilt table keeps one rule per account and vault, and the
        # references to the account and the vault.
        with pytest.raises(sqlite3.IntegrityError):
            run(
                conn,
                "INSERT INTO vault_rules (vault_id, user_id, role)"
                " VALUES (?, ?, 'read')",
                (hr, _MEMBER),
            )
        with pytest.raises(sqlite3.IntegrityError):
            run(
                conn,
                "INSERT INTO vault_rules (vault_id, user_id, role)"
                " VALUES (?, 999, 'read')",
                (hr,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            run(
                conn,
                "INSERT INTO vault_rules (vault_id, user_id, role)"
                " VALUES (999, ?, 'read')",
                (_ADMIN_2,),
            )
    finally:
        conn.close()


def test_a_new_database_takes_the_whole_ladder_too(vault: Path) -> None:
    conn = connect(_db_path(vault))
    try:
        run(
            conn,
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('alice', 'hash', ?)",
            (_THEN,),
        )
        add_rule(conn, 1, "hr", "owner")
        assert _user_version(conn) == _LATEST
        assert run(conn, "SELECT COUNT(*) FROM vaults").fetchone()[0] == 1
    finally:
        conn.close()


def test_agents_get_a_responsible_person_and_people_get_none(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        assert _responsible(conn) == {
            "admin-1": None,
            "admin-2": None,
            "member": None,
            # The admin who minted its earliest token, though a later one
            # was minted by another.
            "agent-late": _ADMIN_2,
            # No admin-minted token: the first admin.
            "agent-orphan": _ADMIN_1,
            # Its creator is deactivated, so the agent would stop working
            # at the upgrade: the first active admin takes it instead.
            "agent-inactive-creator": _ADMIN_1,
            # Not an agent: a provider identity is a way to sign in.
            "sso-person": None,
            "admin-3-inactive": None,
        }
    finally:
        conn.close()


def test_with_no_admin_at_all_an_agent_is_left_without_a_responsible_person(
    vault: Path,
) -> None:
    db_path = _db_path(vault)
    db_path.parent.mkdir(parents=True)
    raw = sqlite3.connect(db_path)
    raw.executescript(_PREVIOUS_RELEASE_SCHEMA)
    raw.execute(
        "INSERT INTO users (username, password_hash, created_at) VALUES ('bot', ?, ?)",
        (_NO_PASSWORD, _THEN),
    )
    raw.commit()
    raw.close()

    conn = connect(db_path)
    try:
        assert _responsible(conn) == {"bot": None}
    finally:
        conn.close()


def test_upgraded_database_reaches_the_latest_version_with_empty_vault_policy(
    vault: Path,
) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        assert _user_version(conn) == _LATEST
        assert run(conn, "SELECT COUNT(*) FROM vault_policy").fetchone()[0] == 0
        columns = [row["name"] for row in run(conn, "PRAGMA table_info(users)")]
        assert "responsible_user_id" in columns
        assert "kind" in columns
        assert (
            run(
                conn, "SELECT 1 FROM sqlite_master WHERE name = 'vault_settings'"
            ).fetchone()
            is None
        )
    finally:
        conn.close()


def test_every_account_gets_the_kind_the_old_derivation_gave_it(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        kinds = {
            row["username"]: row["kind"]
            for row in run(conn, "SELECT username, kind FROM users")
        }
        assert kinds == {
            "admin-1": "person",
            "admin-2": "person",
            "member": "person",
            "agent-late": "agent",
            "agent-orphan": "agent",
            "agent-inactive-creator": "agent",
            # No password, but a provider identity: a person.
            "sso-person": "person",
            "admin-3-inactive": "person",
        }
    finally:
        conn.close()


def _insert_user(
    conn: AccountsStore, name: str, kind: str, responsible: int | None
) -> None:
    run(
        conn,
        "INSERT INTO users"
        " (username, password_hash, created_at, kind, responsible_user_id)"
        " VALUES (?, 'x', ?, ?, ?)",
        (name, _THEN, kind, responsible),
    )


@pytest.mark.parametrize("upgraded", [True, False], ids=["upgraded", "new"])
def test_only_an_agent_has_a_responsible_person_and_kind_is_one_of_two(
    vault: Path, upgraded: bool
) -> None:
    if upgraded:
        _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    try:
        if not upgraded:
            _insert_user(conn, "first", "person", None)
        person = run(conn, "SELECT id FROM users WHERE kind = 'person'").fetchone()[0]
        _insert_user(conn, "bot-a", "agent", person)
        # An agent may lack one (no admin was active to take it over).
        _insert_user(conn, "bot-b", "agent", None)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_user(conn, "mallory", "person", person)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_user(conn, "robot", "robot", None)
        with pytest.raises(sqlite3.IntegrityError):
            run(conn, "UPDATE users SET kind = 'person' WHERE username = 'bot-a'")
        with pytest.raises(sqlite3.IntegrityError):
            run(
                conn,
                "UPDATE users SET responsible_user_id = ? WHERE id = ?",
                (person, person),
            )
        with pytest.raises(sqlite3.IntegrityError):
            run(conn, "UPDATE users SET kind = NULL WHERE id = ?", (person,))
        # Every account made without naming a kind is a person.
        run(
            conn,
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('plain', 'x', ?)",
            (_THEN,),
        )
        assert (
            run(conn, "SELECT kind FROM users WHERE username = 'plain'").fetchone()[0]
            == "person"
        )
    finally:
        conn.close()


def test_a_database_from_a_development_build_is_refused_with_a_message(
    vault: Path,
) -> None:
    """Steps 2 and 3 changed before they shipped: a database that ran the
    earlier form is past version 1 with `vault_rules` still keyed by name."""
    db_path = _db_path(vault)
    db_path.parent.mkdir(parents=True)
    raw = sqlite3.connect(db_path)
    raw.executescript(_PREVIOUS_RELEASE_SCHEMA)
    raw.execute("PRAGMA user_version = 3")
    raw.commit()
    raw.close()

    with pytest.raises(RuntimeError, match="development build.*Delete"):
        connect(db_path)


def _snapshot(conn: AccountsStore) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: [tuple(row) for row in run(conn, f"SELECT * FROM {table}")]
        for table in ("users", "api_tokens", "vaults", "vault_rules", "vault_policy")
    }


def test_migrating_twice_is_a_no_op(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    # An admin's later choices must survive a reopen untouched.
    run(
        conn,
        "UPDATE users SET responsible_user_id = ? WHERE id = ?",
        (_ADMIN_2, _AGENT_NO_CREATOR),
    )
    before = _snapshot(conn)
    sql_before = run(
        conn, "SELECT sql FROM sqlite_master WHERE name = 'vault_rules'"
    ).fetchone()[0]
    conn.close()

    conn = connect(_db_path(vault))
    try:
        assert _snapshot(conn) == before
        assert _user_version(conn) == _LATEST
        assert (
            run(
                conn, "SELECT sql FROM sqlite_master WHERE name = 'vault_rules'"
            ).fetchone()[0]
            == sql_before
        )
        assert _responsible(conn)["agent-orphan"] == _ADMIN_2
    finally:
        conn.close()


def test_database_with_the_new_column_but_version_1_still_reaches_the_latest_version(
    vault: Path,
) -> None:
    """An upgrade cut short outside a transaction leaves the column behind
    without the version: the step must tolerate that."""
    _write_previous_release_db(_db_path(vault))
    raw = sqlite3.connect(_db_path(vault))
    raw.execute(
        "ALTER TABLE users ADD COLUMN responsible_user_id INTEGER REFERENCES users(id)"
    )
    raw.commit()
    raw.close()

    conn = connect(_db_path(vault))
    try:
        assert _user_version(conn) == _LATEST
        assert _responsible(conn)["agent-late"] == _ADMIN_2
    finally:
        conn.close()


@pytest.mark.parametrize(
    "plaintext",
    ["ag_cbm_pat_a", "cbm_pat_legacy", "ag_cbm_pat_c", "cbm_pat_member"],
)
def test_every_existing_token_keeps_working_after_the_upgrade(
    vault: Path, plaintext: str
) -> None:
    _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    try:
        caller = asyncio.run(verify_credential(plaintext, conn))
        assert caller.token_id is not None
    finally:
        conn.close()
