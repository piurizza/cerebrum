"""The first start of 1.0 copies the accounts of 0.10 into the database."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from cerebrum.auth_db import AccountsStore, one
from cerebrum.database import copy_accounts as module
from cerebrum.database.copy_accounts import CopyError, copy_accounts
from tests.accounts_sql import dump, run
from tests.mcp_test_support import mcp_test_client

_FILE = Path(__file__).parent / "data" / "accounts_0_10.sql"


@pytest.fixture(name="old")
def _old(tmp_path: Path) -> Path:
    """The accounts file of 0.10 in its place in the vault."""
    old = tmp_path / "vault" / ".cerebrum" / "auth.sqlite3"
    old.parent.mkdir(parents=True)
    with closing(sqlite3.connect(old)) as conn:
        conn.executescript(_FILE.read_text(encoding="utf-8"))
        conn.execute("PRAGMA journal_mode = WAL")
    return old


def _change(old: Path, statement: str) -> None:
    # Autocommit, as a PRAGMA may need it.
    with closing(sqlite3.connect(old, isolation_level=None)) as conn:
        conn.execute(statement)


def _all(auth_db: AccountsStore, table: str) -> list[dict[str, Any]]:
    return [dict(row) for row in run(auth_db, f"SELECT * FROM {table}")]


def test_every_table_arrives(auth_db: AccountsStore, old: Path) -> None:
    assert copy_accounts(old, auth_db)

    with closing(sqlite3.connect(old)) as conn:
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'"
        ).fetchall():
            there = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert there > 0, table
            assert len(_all(auth_db, table)) == there, table


def test_the_values_keep_their_meaning(auth_db: AccountsStore, old: Path) -> None:
    copy_accounts(old, auth_db)

    agent, zoe, admin = _all(auth_db, "users")
    assert (agent["kind"], agent["responsible_user_id"]) == ("agent", admin["id"])
    assert (zoe["username"], zoe["is_active"], zoe["is_admin"]) == ("Zoë", False, False)
    assert zoe["created_at"] == datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    assert admin["is_admin"] is True
    token = _all(auth_db, "api_tokens")[0]
    assert (token["read_only"], token["vaults"]) == (True, [1, 3])
    assert token["expires_at"] == datetime(2027, 1, 2, tzinfo=UTC)
    settings = _all(auth_db, "instance_settings")[0]
    assert (settings["activity_log"], settings["token_max_days"]) == (False, 365)
    assert _all(auth_db, "proposals")[0]["text"] == "new\ttext\\n\n\\.\n"
    assert _all(auth_db, "proposals")[0]["base_text"] == ""
    # Sessions go on: their tokens name it.
    audience = _all(auth_db, "instance")[0]["audience"]
    assert audience == "cerebrum:0123456789abcdef0123456789abcdef"


def test_what_postgresql_cannot_hold_is_left_out(
    auth_db: AccountsStore, old: Path
) -> None:
    _change(old, "UPDATE activity SET path = 'a' || char(0) || 'b' WHERE id = 41")

    copy_accounts(old, auth_db)

    logged = _all(auth_db, "activity")[0]
    assert logged["path"] == "ab"
    assert logged["detail"] == {"mode": "append", "text": "ab\\u0000 😀 ?"}


def test_new_rows_get_numbers_that_no_row_ever_had(
    auth_db: AccountsStore, old: Path
) -> None:
    copy_accounts(old, auth_db)

    added = run(
        auth_db,
        "INSERT INTO activity (at, user_id, channel, action)"
        " VALUES (now(), 4, 'web', 'login') RETURNING id",
    )
    # 99 was logged and deleted by 0.10.
    assert one(added)["id"] == 100


def test_the_file_is_only_read(auth_db: AccountsStore, old: Path) -> None:
    before = old.read_bytes()
    copy_accounts(old, auth_db)
    assert old.read_bytes() == before


def test_a_database_with_accounts_is_left_alone(
    auth_db: AccountsStore, old: Path
) -> None:
    assert copy_accounts(old, auth_db)
    before = dump(auth_db)
    assert not copy_accounts(old, auth_db)
    assert dump(auth_db) == before


def test_a_file_without_accounts_is_not_copied(
    auth_db: AccountsStore, old: Path
) -> None:
    _change(old, "DELETE FROM users")
    assert not copy_accounts(old, auth_db)
    assert _all(auth_db, "vaults") == []


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ("UPDATE invites SET expires_at = 'soon'", "invites.expires_at has a value"),
        ("UPDATE vault_rules SET user_id = 999 WHERE user_id = 1", "999"),
        ("DROP TABLE proposals", "no such table"),
        ("PRAGMA user_version = 3", "Update to 0.10 first"),
        ("PRAGMA user_version = 6", "doesn't know"),
    ],
)
def test_a_file_that_cannot_be_copied_changes_nothing(
    auth_db: AccountsStore, old: Path, change: str, said: str
) -> None:
    _change(old, change)
    before = dump(auth_db)
    with pytest.raises(CopyError, match=said) as refused:
        copy_accounts(old, auth_db)
    assert "Nothing was changed" in str(refused.value)
    assert dump(auth_db) == before


def test_a_count_that_differs_changes_nothing(
    auth_db: AccountsStore, old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = dump(auth_db)
    monkeypatch.setattr(module, "one", lambda _cursor: {"n": 0})
    with pytest.raises(CopyError, match="users has 3 rows, and 0 arrived"):
        copy_accounts(old, auth_db)
    assert dump(auth_db) == before


def test_the_server_copies_them_once(
    old: Path, monkeypatch: pytest.MonkeyPatch, auth_db: AccountsStore
) -> None:
    vault = old.parent.parent
    with mcp_test_client(vault, monkeypatch) as client:
        assert client.get("/api/health").status_code == 200
    names = {row["username"] for row in _all(auth_db, "users")}
    assert names == {"agent", "Zoë", "admin"}
    assert (old.parent / "auth.sqlite3.copied").is_file()

    # Its database lost: what was revoked since must not work again unasked.
    run(auth_db, "TRUNCATE users CASCADE")
    with (
        pytest.raises(RuntimeError, match="already copied"),
        mcp_test_client(vault, monkeypatch),
    ):
        pass


def _starts(old: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with mcp_test_client(old.parent.parent, monkeypatch) as client:
        assert client.get("/api/health").status_code == 200


def test_a_server_that_first_ran_without_them_copies_them_later(
    old: Path, monkeypatch: pytest.MonkeyPatch, auth_db: AccountsStore
) -> None:
    # As when a new install gets the files of the old one.
    away = old.rename(old.parent.parent.parent / "away")
    _starts(old, monkeypatch)
    assert _all(auth_db, "vaults")

    away.rename(old)
    _starts(old, monkeypatch)
    assert len(_all(auth_db, "users")) == 3


def test_a_copy_that_was_not_noted_is_noted_later(
    old: Path, monkeypatch: pytest.MonkeyPatch, auth_db: AccountsStore
) -> None:
    note = old.with_name("auth.sqlite3.copied")
    copy_accounts(old, auth_db)
    _starts(old, monkeypatch)
    assert note.is_file()


def test_the_accounts_of_another_server_are_not_noted(
    old: Path, monkeypatch: pytest.MonkeyPatch, auth_db: AccountsStore
) -> None:
    run(
        auth_db,
        "INSERT INTO users (username, password_hash, created_at)"
        " VALUES ('mine', 'x', now())",
    )
    _starts(old, monkeypatch)
    assert not old.with_name("auth.sqlite3.copied").exists()


def test_changes_made_by_the_older_version_afterwards_are_named(
    old: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _starts(old, monkeypatch)
    _starts(old, monkeypatch)
    assert "was used after" not in caplog.text

    note = old.with_name("auth.sqlite3.copied")
    os.utime(note, (0, 0))
    _starts(old, monkeypatch)
    assert "was used after its accounts were copied" in caplog.text


def test_what_is_only_in_the_wal_is_copied(
    auth_db: AccountsStore, old: Path, tmp_path: Path
) -> None:
    # As 0.10 leaves it when it is killed.
    killed = tmp_path / "killed.sqlite3"
    with closing(sqlite3.connect(old)) as conn:
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        with conn:
            conn.execute("UPDATE users SET username = 'late' WHERE id = 4")
        for end in ("", "-wal"):
            shutil.copy(f"{old}{end}", f"{killed}{end}")
    wal = Path(f"{killed}-wal").read_bytes()
    copy_accounts(killed, auth_db)
    assert "late" in {row["username"] for row in _all(auth_db, "users")}
    assert Path(f"{killed}-wal").read_bytes() == wal


def test_a_configured_file_that_is_missing_stops_the_start(
    old: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Those in the vault may be another server's.
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(tmp_path / "state" / "a.sqlite3"))
    with (
        pytest.raises(RuntimeError, match="which isn't there"),
        mcp_test_client(old.parent.parent, monkeypatch),
    ):
        pass


def test_a_proposal_with_a_very_long_path_is_copied(
    auth_db: AccountsStore, old: Path
) -> None:
    path = "/".join(hashlib.sha512(b"%d" % n).hexdigest() for n in range(28)) + ".md"
    _change(old, f"UPDATE proposals SET path = '{path}', state = 'open'")

    copy_accounts(old, auth_db)

    assert _all(auth_db, "proposals")[0]["path"] == path


def test_a_failure_does_not_show_the_row(auth_db: AccountsStore, old: Path) -> None:
    with auth_db.writing() as conn:
        conn.execute("ALTER TABLE users ADD CHECK (username <> 'Zoë')")

    with pytest.raises(CopyError, match="violates check constraint") as raised:
        copy_accounts(old, auth_db)

    assert "argon2" not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
