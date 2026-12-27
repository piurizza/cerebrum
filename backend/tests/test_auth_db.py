from __future__ import annotations

import errno
import os
import sqlite3
from pathlib import Path

import pytest

from cerebrum import auth_db
from tests.accounts_sql import raw
from tests.mcp_test_support import issue_test_access_token, mcp_test_client
from tests.vault_rows import vault_id


def connect(db_path: Path) -> sqlite3.Connection:
    return raw(auth_db.connect(db_path))


def _auth_db_path(vault: Path) -> Path:
    return vault / ".cerebrum" / "auth.sqlite3"


def test_connect_creates_db_file_and_all_tables(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        assert _auth_db_path(vault).exists()
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {
            "users",
            "refresh_tokens",
            "api_tokens",
            "invites",
            "oidc_identities",
            "vaults",
            "vault_rules",
            "vault_policy",
        } <= tables
        assert not {"runtime_vaults", "vault_settings"} & tables
    finally:
        conn.close()


def test_connect_enables_foreign_keys(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        (enabled,) = conn.execute("PRAGMA foreign_keys").fetchone()
        assert enabled == 1
    finally:
        conn.close()


def test_connect_twice_is_idempotent_and_preserves_rows(vault: Path) -> None:
    db_path = _auth_db_path(vault)
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO users (username, password_hash, created_at) "
        "VALUES ('alice', 'hash', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()

    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT username FROM users").fetchall()
        assert [row["username"] for row in rows] == ["alice"]
    finally:
        conn.close()


def test_refresh_token_with_unknown_user_id_fails_fk_constraint(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO refresh_tokens "
                "(user_id, token_hash, family_id, expires_at) "
                "VALUES (999, 'hash', 'family', '2026-01-01T00:00:00')"
            )
    finally:
        conn.close()


def test_api_token_with_unknown_user_id_fails_fk_constraint(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO api_tokens (user_id, name, token_hash, created_at) "
                "VALUES (999, 'token', 'hash', '2026-01-01T00:00:00')"
            )
    finally:
        conn.close()


def test_invite_with_unknown_created_by_fails_fk_constraint(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO invites (token_hash, created_by, expires_at) "
                "VALUES ('hash', 999, '2026-01-01T00:00:00')"
            )
    finally:
        conn.close()


def _insert_identity(
    conn: sqlite3.Connection, issuer: str, subject: str, user_id: int
) -> None:
    conn.execute(
        "INSERT INTO oidc_identities (issuer, subject, user_id, created_at) "
        "VALUES (?, ?, ?, '2026-01-01T00:00:00')",
        (issuer, subject, user_id),
    )


def _insert_alice(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "INSERT INTO users (username, password_hash, created_at) "
        "VALUES ('alice', 'hash', '2026-01-01T00:00:00')"
    )
    return int(cursor.lastrowid or 0)


def test_connect_twice_keeps_oidc_identities(vault: Path) -> None:
    db_path = _auth_db_path(vault)
    conn = connect(db_path)
    user_id = _insert_alice(conn)
    _insert_identity(conn, "https://idp.example", "sub-1", user_id)
    conn.commit()
    conn.close()

    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT issuer, subject, user_id, display_name FROM oidc_identities"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("https://idp.example", "sub-1", user_id, None)
        ]
    finally:
        conn.close()


def test_oidc_identity_with_unknown_user_id_fails_fk_constraint(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            _insert_identity(conn, "https://idp.example", "sub-1", 999)
    finally:
        conn.close()


def test_one_provider_subject_maps_to_one_account(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        user_id = _insert_alice(conn)
        bob_id = int(
            conn.execute(
                "INSERT INTO users (username, password_hash, created_at) "
                "VALUES ('bob', 'hash', '2026-01-01T00:00:00')"
            ).lastrowid
            or 0
        )
        _insert_identity(conn, "https://idp.example", "sub-1", user_id)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_identity(conn, "https://idp.example", "sub-1", bob_id)
    finally:
        conn.close()


def test_one_account_links_at_most_one_identity_per_issuer(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        user_id = _insert_alice(conn)
        _insert_identity(conn, "https://idp.example", "sub-1", user_id)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_identity(conn, "https://idp.example", "sub-2", user_id)
        # A different issuer (after a provider switch) is a separate link.
        _insert_identity(conn, "https://other-idp.example", "sub-1", user_id)
    finally:
        conn.close()


# The two tables a v0.6.0 accounts database holds that the migration steps
# touch, as v0.6.0 created them, at user_version 0.
_V0_6_0_SCHEMA = """
CREATE TABLE users (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    username              TEXT NOT NULL UNIQUE,
    password_hash         TEXT NOT NULL,
    is_admin              INTEGER NOT NULL DEFAULT 0,
    is_active             INTEGER NOT NULL DEFAULT 1,
    created_at            TEXT NOT NULL,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until          TEXT
);
CREATE TABLE api_tokens (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
INSERT INTO users (username, password_hash, created_at)
    VALUES ('alice', 'hash', '2026-01-01T00:00:00');
INSERT INTO api_tokens (user_id, name, token_hash, created_at)
    VALUES (1, 'laptop', 'hash-1', '2026-01-01T00:00:00'),
           (1, 'agent', 'hash-2', '2026-01-02T00:00:00');
"""


def _write_v0_6_0_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(_V0_6_0_SCHEMA)
    conn.close()


# Where a fully migrated database stands. Every step this file's tests care
# about is step 1, but a database that has run it has run the later ones too.
_LATEST_VERSION = len(auth_db._MIGRATIONS)  # pylint: disable=protected-access


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _token_columns(conn: sqlite3.Connection) -> list[str]:
    return [row["name"] for row in conn.execute("PRAGMA table_info(api_tokens)")]


def test_v0_6_0_db_gains_token_columns_and_reaches_the_latest_version(
    vault: Path,
) -> None:
    db_path = _auth_db_path(vault)
    _write_v0_6_0_db(db_path)

    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name, read_only, created_by FROM api_tokens ORDER BY id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("laptop", 0, None),
            ("agent", 0, None),
        ]
        assert _user_version(conn) == _LATEST_VERSION
    finally:
        conn.close()


def test_new_db_has_token_columns_and_starts_at_the_latest_version(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        assert {"read_only", "created_by"} <= set(_token_columns(conn))
        assert _user_version(conn) == _LATEST_VERSION
    finally:
        conn.close()


def test_reopening_a_migrated_db_applies_nothing_and_changes_nothing(
    vault: Path,
) -> None:
    db_path = _auth_db_path(vault)
    _write_v0_6_0_db(db_path)
    conn = connect(db_path)
    conn.execute("UPDATE api_tokens SET read_only = 1, created_by = 1 WHERE id = 2")
    conn.commit()
    columns_before = _token_columns(conn)
    conn.close()

    conn = connect(db_path)
    try:
        assert _token_columns(conn) == columns_before
        rows = conn.execute(
            "SELECT read_only, created_by FROM api_tokens ORDER BY id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [(0, None), (1, 1)]
        assert _user_version(conn) == _LATEST_VERSION
    finally:
        conn.close()


def test_db_with_the_columns_but_version_0_reaches_the_latest_version(
    vault: Path,
) -> None:
    db_path = _auth_db_path(vault)
    conn = connect(db_path)
    conn.execute("PRAGMA user_version = 0")
    conn.close()

    conn = connect(db_path)
    try:
        assert _user_version(conn) == _LATEST_VERSION
    finally:
        conn.close()


def test_db_with_only_one_of_the_columns_gains_the_other(vault: Path) -> None:
    db_path = _auth_db_path(vault)
    _write_v0_6_0_db(db_path)
    raw = sqlite3.connect(db_path)
    raw.execute(
        "ALTER TABLE api_tokens ADD COLUMN read_only INTEGER NOT NULL DEFAULT 0"
    )
    raw.close()

    conn = connect(db_path)
    try:
        assert _token_columns(conn).count("read_only") == 1
        assert "created_by" in _token_columns(conn)
        assert _user_version(conn) == _LATEST_VERSION
    finally:
        conn.close()


def test_failed_migration_step_rolls_back_and_leaves_the_version(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _auth_db_path(vault)
    _write_v0_6_0_db(db_path)

    def add_column_then_fail(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE api_tokens ADD COLUMN half_done TEXT")
        raise sqlite3.OperationalError("step failed")

    steps = auth_db._MIGRATIONS  # pylint: disable=protected-access
    monkeypatch.setattr(auth_db, "_MIGRATIONS", (*steps, add_column_then_fail))
    with pytest.raises(sqlite3.OperationalError, match="step failed"):
        connect(db_path)

    raw = sqlite3.connect(db_path)
    raw.row_factory = sqlite3.Row
    try:
        # The real steps committed on their own; the failing one left no trace.
        assert "read_only" in _token_columns(raw)
        assert "half_done" not in _token_columns(raw)
        assert _user_version(raw) == _LATEST_VERSION
    finally:
        raw.close()


def _insert_rule(
    conn: sqlite3.Connection, user_id: int, vault_name: str, role: str
) -> None:
    conn.execute(
        "INSERT INTO vault_rules (vault_id, user_id, role) VALUES (?, ?, ?)",
        (vault_id(auth_db.AccountsStore(conn), vault_name), user_id, role),
    )


def test_vault_rules_accept_read_write_and_none(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        user_id = _insert_alice(conn)
        _insert_rule(conn, user_id, "@main", "none")
        _insert_rule(conn, user_id, "team", "read")
        _insert_rule(conn, user_id, "agents", "write")
        rows = conn.execute(
            "SELECT vaults.key, vault_rules.role FROM vault_rules"
            " JOIN vaults ON vaults.id = vault_rules.vault_id ORDER BY vaults.key"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("@main", "none"),
            ("agents", "write"),
            ("team", "read"),
        ]
    finally:
        conn.close()


def test_second_rule_for_the_same_account_and_vault_fails(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        user_id = _insert_alice(conn)
        _insert_rule(conn, user_id, "team", "read")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_rule(conn, user_id, "team", "write")
    finally:
        conn.close()


def test_vault_rule_role_outside_read_write_none_fails(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        user_id = _insert_alice(conn)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_rule(conn, user_id, "team", "admin")
    finally:
        conn.close()


def test_vault_rule_with_unknown_user_id_fails_fk_constraint(vault: Path) -> None:
    conn = connect(_auth_db_path(vault))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            _insert_rule(conn, 999, "team", "read")
    finally:
        conn.close()


def test_app_keeps_accounts_where_cerebrum_auth_db_path_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    accounts_db = tmp_path / "state" / "auth.sqlite3"
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(accounts_db))

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        authed = client.get(
            "/api/vault-settings", headers={"Authorization": f"Bearer {token}"}
        )

    assert authed.status_code == 200
    assert accounts_db.is_file()
    assert not _auth_db_path(vault).exists()


def test_app_refuses_to_start_when_it_cannot_look_for_the_old_accounts_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `Path.exists()` says False here from Python 3.14 on, which would start
    # with an empty accounts database.
    vault = tmp_path / "vault"
    old = _auth_db_path(vault)
    connect(old).close()
    configured = tmp_path / "state" / "auth.sqlite3"
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(configured))
    real_stat = Path.stat

    def stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == old:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)

    with (
        pytest.raises(RuntimeError, match="Can't check whether the accounts"),
        mcp_test_client(vault, monkeypatch),
    ):
        pass

    assert not configured.exists()


def test_app_refuses_to_start_when_accounts_db_was_not_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The variable was set before the file was moved: starting would create
    # an empty accounts database and re-arm the setup token.
    vault = tmp_path / "vault"
    connect(_auth_db_path(vault)).close()
    monkeypatch.setenv(
        "CEREBRUM_AUTH_DB_PATH", str(tmp_path / "state" / "auth.sqlite3")
    )

    with (
        pytest.raises(RuntimeError, match="still at"),
        mcp_test_client(vault, monkeypatch),
    ):
        pass

    assert not (tmp_path / "state" / "auth.sqlite3").exists()


def test_refusal_explains_how_to_start_a_second_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The in-vault database may belong to another instance serving the same
    # vault (a read-only second instance): the message must not only say
    # "move it", which would empty that instance's accounts.
    vault = tmp_path / "vault"
    connect(_auth_db_path(vault)).close()
    monkeypatch.setenv(
        "CEREBRUM_AUTH_DB_PATH", str(tmp_path / "state" / "auth.sqlite3")
    )

    with (
        pytest.raises(RuntimeError, match="another Cerebrum") as refused,
        mcp_test_client(vault, monkeypatch),
    ):
        pass

    assert "empty file" in str(refused.value)


def test_read_only_second_instance_starts_with_an_empty_accounts_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The documented second instance: the main instance keeps its accounts
    # in the vault; this one gets its own, created as an empty file first.
    vault = tmp_path / "vault"
    main_accounts = _auth_db_path(vault)
    connect(main_accounts).close()
    main_before = main_accounts.read_bytes()
    state = tmp_path / "state"
    state.mkdir()
    (state / "auth.sqlite3").touch()
    monkeypatch.setenv("CEREBRUM_VAULT_READ_ONLY", "true")
    monkeypatch.setenv("CEREBRUM_INDEX_PATH", str(state / "index.sqlite3"))
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(state / "auth.sqlite3"))

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        assert (
            client.get(
                "/api/vault-settings", headers={"Authorization": f"Bearer {token}"}
            ).json()["read_only"]
            is True
        )

    assert main_accounts.read_bytes() == main_before


def test_app_starts_once_the_accounts_db_was_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    moved = tmp_path / "state" / "auth.sqlite3"
    connect(moved).close()
    connect(_auth_db_path(vault)).close()  # a leftover copy is fine
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(moved))

    with mcp_test_client(vault, monkeypatch) as client:
        assert client.get("/api/health").status_code == 200
