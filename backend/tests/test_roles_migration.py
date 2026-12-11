"""The accounts-database steps behind the vault role ladder, the
responsible person of every agent, and per-vault settings: a database
from the previous release upgrades in place, keeps what it holds, and
every existing token keeps working (R5, R9, KTD7, KTD18)."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

from cerebrum.accounts.tokens import api_token_hash
from cerebrum.auth import verify_credential
from cerebrum.auth_db import connect
from tests.test_auth_db import _V0_6_0_SCHEMA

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
PRAGMA user_version = 1;
"""
)

_NO_PASSWORD = "!no-password"
_THEN = "2026-01-01T00:00:00"

# Ids in the seeded database.
_ADMIN_1 = 1  # the first admin, signs in with a password
_ADMIN_2 = 2  # a second admin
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
        ],
    )
    raw.commit()
    raw.close()


def _responsible(conn: sqlite3.Connection) -> dict[str, int | None]:
    rows = conn.execute("SELECT username, responsible_user_id FROM users")
    return {row["username"]: row["responsible_user_id"] for row in rows}


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def test_rules_keep_their_roles_through_the_upgrade(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        rows = conn.execute(
            "SELECT user_id, vault_name, role FROM vault_rules ORDER BY rowid"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (_MEMBER, "@main", "none"),
            (_MEMBER, "hr", "read"),
            (_AGENT_MINTED_LATE_BY_1, "hr", "write"),
        ]
    finally:
        conn.close()


def test_the_upgraded_rules_table_takes_the_whole_ladder(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    try:
        for index, role in enumerate(
            ("none", "read", "propose", "write", "maintainer", "owner")
        ):
            conn.execute(
                "INSERT INTO vault_rules (user_id, vault_name, role) VALUES (?, ?, ?)",
                (_ADMIN_2, f"vault-{index}", role),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO vault_rules (user_id, vault_name, role)"
                " VALUES (?, 'x', 'superuser')",
                (_ADMIN_2,),
            )
        # The rebuilt table keeps one rule per account and vault, and the
        # reference to the account.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO vault_rules (user_id, vault_name, role)"
                " VALUES (?, 'hr', 'read')",
                (_MEMBER,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO vault_rules (user_id, vault_name, role)"
                " VALUES (999, 'hr', 'read')"
            )
    finally:
        conn.close()


def test_a_new_database_takes_the_whole_ladder_too(vault: Path) -> None:
    conn = connect(_db_path(vault))
    try:
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('alice', 'hash', ?)",
            (_THEN,),
        )
        conn.execute(
            "INSERT INTO vault_rules (user_id, vault_name, role)"
            " VALUES (1, 'hr', 'owner')"
        )
        assert _user_version(conn) == 3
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


def test_upgraded_database_reaches_version_3_with_empty_vault_settings(
    vault: Path,
) -> None:
    _write_previous_release_db(_db_path(vault))

    conn = connect(_db_path(vault))
    try:
        assert _user_version(conn) == 3
        assert conn.execute("SELECT COUNT(*) FROM vault_settings").fetchone()[0] == 0
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(users)")]
        assert "responsible_user_id" in columns
    finally:
        conn.close()


def test_vault_settings_hold_a_default_access_up_to_write_and_a_review_period(
    vault: Path,
) -> None:
    conn = connect(_db_path(vault))
    try:
        for index, access in enumerate(("none", "read", "propose", "write")):
            conn.execute(
                "INSERT INTO vault_settings (vault_name, access_without_rule)"
                " VALUES (?, ?)",
                (f"v{index}", access),
            )
        conn.execute(
            "INSERT INTO vault_settings (vault_name, review_period_days)"
            " VALUES ('review', 14)"
        )
        row = conn.execute(
            "SELECT access_without_rule, review_period_days FROM vault_settings"
            " WHERE vault_name = 'review'"
        ).fetchone()
        # A setting left unset is NULL: the instance default applies.
        assert tuple(row) == (None, 14)
        for access in ("maintainer", "owner", "admin"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO vault_settings (vault_name, access_without_rule)"
                    " VALUES ('bad', ?)",
                    (access,),
                )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO vault_settings (vault_name, review_period_days)"
                " VALUES ('bad', 0)"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO vault_settings (vault_name) VALUES ('v0')")
    finally:
        conn.close()


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
        for table in ("users", "api_tokens", "vault_rules", "vault_settings")
    }


def test_migrating_twice_is_a_no_op(vault: Path) -> None:
    _write_previous_release_db(_db_path(vault))
    conn = connect(_db_path(vault))
    # An admin's later choices must survive a reopen untouched.
    conn.execute(
        "UPDATE users SET responsible_user_id = ? WHERE id = ?",
        (_ADMIN_2, _AGENT_NO_CREATOR),
    )
    conn.commit()
    before = _snapshot(conn)
    sql_before = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'vault_rules'"
    ).fetchone()[0]
    conn.close()

    conn = connect(_db_path(vault))
    try:
        assert _snapshot(conn) == before
        assert _user_version(conn) == 3
        assert (
            conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'vault_rules'"
            ).fetchone()[0]
            == sql_before
        )
        assert _responsible(conn)["agent-orphan"] == _ADMIN_2
    finally:
        conn.close()


def test_database_with_the_new_column_but_version_1_still_reaches_version_3(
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
        assert _user_version(conn) == 3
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
