"""What the accounts database itself refuses, and the 0.10 one that is left."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import psycopg
import pytest

from cerebrum.auth_db import AccountsStore, one
from tests.accounts_sql import run
from tests.mcp_test_support import mcp_test_client
from tests.vault_rows import add_rule, vault_id


def _user(auth_db: AccountsStore, name: str) -> int:
    added = run(
        auth_db,
        "INSERT INTO users (username, password_hash, created_at)"
        " VALUES (%s, 'hash', now()) RETURNING id",
        (name,),
    )
    return int(one(added)["id"])


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO refresh_tokens (user_id, token_hash, family_id, expires_at)"
        " VALUES (999, 'hash', 'family', now())",
        "INSERT INTO api_tokens (user_id, name, token_hash, created_at)"
        " VALUES (999, 'token', 'hash', now())",
        "INSERT INTO invites (token_hash, created_by, expires_at)"
        " VALUES ('hash', 999, now())",
        "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
        " VALUES ('https://idp.example', 'sub-1', 999, now())",
    ],
)
def test_nothing_belongs_to_an_account_that_is_not_there(
    auth_db: AccountsStore, statement: str
) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        run(auth_db, statement)


def _identity(auth_db: AccountsStore, issuer: str, subject: str, user: int) -> None:
    run(
        auth_db,
        "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
        " VALUES (%s, %s, %s, now())",
        (issuer, subject, user),
    )


def test_one_provider_subject_maps_to_one_account(auth_db: AccountsStore) -> None:
    _identity(auth_db, "https://idp.example", "sub-1", _user(auth_db, "alice"))
    bob = _user(auth_db, "bob")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _identity(auth_db, "https://idp.example", "sub-1", bob)


def test_one_account_links_at_most_one_identity_per_issuer(
    auth_db: AccountsStore,
) -> None:
    alice = _user(auth_db, "alice")
    _identity(auth_db, "https://idp.example", "sub-1", alice)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _identity(auth_db, "https://idp.example", "sub-2", alice)
    # A different issuer (after a provider switch) is a separate link.
    _identity(auth_db, "https://other-idp.example", "sub-1", alice)


def test_a_rule_is_one_role_for_an_account_that_is_there(
    auth_db: AccountsStore,
) -> None:
    alice = _user(auth_db, "alice")
    add_rule(auth_db, alice, "team", "read")
    again = "INSERT INTO vault_rules (vault_id, user_id, role) VALUES (%s, %s, 'write')"
    with pytest.raises(psycopg.errors.UniqueViolation):
        run(auth_db, again, (vault_id(auth_db, "team"), alice))
    with pytest.raises(psycopg.errors.CheckViolation):
        add_rule(auth_db, alice, "other", "admin")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_rule(auth_db, 999, "team", "read")


@pytest.mark.parametrize(
    ("kind", "responsible"), [("person", True), ("robot", False), ("robot", True)]
)
def test_only_an_agent_has_a_responsible_person_and_kind_is_one_of_two(
    auth_db: AccountsStore, kind: str, responsible: bool
) -> None:
    admin = _user(auth_db, "admin")
    values = (kind, admin if responsible else None)
    with pytest.raises(psycopg.errors.CheckViolation):
        run(
            auth_db,
            "INSERT INTO users"
            " (username, password_hash, created_at, kind, responsible_user_id)"
            " VALUES ('bot', 'x', now(), %s, %s)",
            values,
        )


# The accounts of 0.10, which must not be left behind without a word.


def _old_accounts(vault: Path) -> Path:
    file = vault / ".cerebrum" / "auth.sqlite3"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"SQLite format 3\0")
    return file


def test_the_server_refuses_to_start_without_the_accounts_of_0_10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _old_accounts(tmp_path / "vault")
    with (
        pytest.raises(RuntimeError, match="accounts of Cerebrum 0.10") as refused,
        mcp_test_client(tmp_path / "vault", monkeypatch),
    ):
        pass
    assert str(old) in str(refused.value)


def test_it_refuses_when_it_cannot_look_for_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `Path.exists()` says False here from Python 3.14 on.
    old = _old_accounts(tmp_path / "vault")
    real_stat = Path.stat

    def stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == old:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)
    with (
        pytest.raises(RuntimeError, match="Can't check whether the accounts"),
        mcp_test_client(tmp_path / "vault", monkeypatch),
    ):
        pass


def test_a_database_with_accounts_starts_beside_the_old_file(
    auth_db: AccountsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_accounts(tmp_path / "vault")
    _user(auth_db, "alice")
    with mcp_test_client(tmp_path / "vault", monkeypatch) as client:
        assert client.get("/api/health").status_code == 200


def test_an_empty_file_says_that_the_accounts_there_are_of_another_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A second server on the same vault, as the documentation sets it up.
    _old_accounts(tmp_path / "vault")
    own = tmp_path / "state" / "auth.sqlite3"
    own.parent.mkdir()
    own.touch()
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(own))
    with mcp_test_client(tmp_path / "vault", monkeypatch) as client:
        assert client.get("/api/health").status_code == 200
