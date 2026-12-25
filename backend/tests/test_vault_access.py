"""`vault_role`, the one rule for an account's vault access: admins (who
act as owners), then the account's rule (`vault_rules`), then the vault's default
(`CEREBRUM_MAIN_VAULT_ACCESS` on the main vault), capped by a read-only
vault -- directly, over REST and over MCP (AE1, AE2)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from pydantic import ValidationError

from cerebrum.accounts.vault_access import MAIN_VAULT_KEY, rule_key, vault_role
from cerebrum.main import create_app
from cerebrum.settings import AccessLevel, VaultConfig, get_settings
from tests.mcp_test_support import (
    add_accounts,
    extra_vaults_env,
    issue_test_access_token,
    multi_vault_mcp,
)
from tests.test_mcp_tools import _call, _write_note
from tests.test_settings import _vault_settings
from tests.test_vault_routes import sign_up_member, vault_config
from tests.vault_rows import add_rule

_ADMIN = "1"
_MEMBER = "2"
_MAIN = vault_config(is_default=True)
_NOT_FOUND = {"detail": "Vault not found", "code": "vault_not_found"}
_READ_ONLY = {"detail": "This vault is read-only", "code": "vault_read_only"}


@pytest.fixture
def accounts(auth_db: sqlite3.Connection) -> sqlite3.Connection:
    """`auth_db` holding the admin `1` and the plain member `2`."""
    created = datetime.now(UTC).isoformat()
    with auth_db:
        auth_db.executemany(
            "INSERT INTO users (id, username, password_hash, is_admin, created_at)"
            " VALUES (?, ?, 'x', ?, ?)",
            [(1, "admin", 1, created), (2, "member", 0, created)],
        )
    return auth_db


def _rule(
    auth_db: sqlite3.Connection, user_id: str, vault: VaultConfig, role: str
) -> None:
    add_rule(auth_db, int(user_id), rule_key(vault), role)


# The setting.


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", "write"), (" Read ", "read"), ("NONE", "none"), ("write", "write")],
)
def test_main_vault_access_ignores_case_and_blank_means_write(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    settings = _vault_settings(
        monkeypatch,
        [{"name": "work", "path": "/work"}],
        CEREBRUM_MAIN_VAULT_ACCESS=raw,
    )

    assert settings.cerebrum_main_vault_access == expected
    # It is the main vault's default only; other vaults give nothing.
    assert [c.access_without_rule for c in settings.vault_configs()] == [
        expected,
        "none",
    ]


def test_unknown_main_vault_access_fails_startup_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="cerebrum_main_vault_access"):
        _vault_settings(monkeypatch, CEREBRUM_MAIN_VAULT_ACCESS="admin")


# `vault_role` itself.


@pytest.mark.parametrize(
    ("user_id", "is_default", "read_only", "role"),
    [
        (_ADMIN, True, False, "owner"),
        (_ADMIN, False, False, "owner"),
        (_ADMIN, False, True, "read"),
        (_ADMIN, True, True, "read"),
        (_MEMBER, True, False, "write"),
        (_MEMBER, True, True, "read"),
        (_MEMBER, False, False, None),
        (_MEMBER, False, True, None),
    ],
)
def test_without_rules_a_member_gets_main_only_and_an_admin_everything(
    accounts: sqlite3.Connection,
    user_id: str,
    is_default: bool,
    read_only: bool,
    role: str | None,
) -> None:
    """AE2: with no rules and the default setting, as in v0.6.0."""
    config = vault_config(is_default=is_default, read_only=read_only)

    assert vault_role(accounts, user_id, config) == role


@pytest.mark.parametrize(("rule", "role"), [("read", "read"), ("write", "write")])
def test_a_rule_gives_its_role(
    accounts: sqlite3.Connection, rule: str, role: str
) -> None:
    work = vault_config()
    _rule(accounts, _MEMBER, work, rule)

    assert vault_role(accounts, _MEMBER, work) == role


def test_a_read_only_vault_caps_a_write_rule_and_an_admin_at_read(
    accounts: sqlite3.Connection,
) -> None:
    archive = vault_config("archive", read_only=True)
    _rule(accounts, _MEMBER, archive, "write")

    assert vault_role(accounts, _MEMBER, archive) == "read"
    assert vault_role(accounts, _ADMIN, archive) == "read"


def test_a_none_rule_on_main_overrides_the_default(
    accounts: sqlite3.Connection,
) -> None:
    _rule(accounts, _MEMBER, _MAIN, "none")

    assert vault_role(accounts, _MEMBER, _MAIN) is None


def test_rules_on_an_admin_are_ignored(accounts: sqlite3.Connection) -> None:
    work = vault_config()
    _rule(accounts, _ADMIN, _MAIN, "none")
    _rule(accounts, _ADMIN, work, "read")

    assert vault_role(accounts, _ADMIN, _MAIN) == "owner"
    assert vault_role(accounts, _ADMIN, work) == "owner"


@pytest.mark.parametrize(
    ("setting", "role"), [("write", "write"), ("read", "read"), ("none", None)]
)
def test_the_main_vault_default_applies_only_without_a_rule(
    accounts: sqlite3.Connection, setting: AccessLevel, role: str | None
) -> None:
    main = vault_config(is_default=True, access_without_rule=setting)
    _rule(accounts, _MEMBER, vault_config("other"), "write")

    assert vault_role(accounts, _MEMBER, main) == role
    _rule(accounts, _MEMBER, main, "read")
    assert vault_role(accounts, _MEMBER, main) == "read"


def test_main_vault_rules_are_kept_under_the_reserved_key_whatever_its_name(
    accounts: sqlite3.Connection,
) -> None:
    _rule(accounts, _MEMBER, _MAIN, "none")
    renamed = vault_config("personal", is_default=True)

    assert rule_key(_MAIN) == rule_key(renamed) == MAIN_VAULT_KEY
    assert vault_role(accounts, _MEMBER, renamed) is None


def test_a_rule_under_the_main_vaults_name_does_not_reach_it(
    accounts: sqlite3.Connection,
) -> None:
    """Only `@main` keys the main vault; a rule under its current name
    belongs to an extra vault of that name, which no server has now."""
    _rule(accounts, _MEMBER, vault_config("default"), "none")

    assert vault_role(accounts, _MEMBER, _MAIN) == "write"


def test_another_accounts_rule_does_not_apply(accounts: sqlite3.Connection) -> None:
    work = vault_config()
    _rule(accounts, _ADMIN, work, "none")
    _rule(accounts, _MEMBER, work, "write")
    _rule(accounts, _MEMBER, _MAIN, "none")

    assert vault_role(accounts, _MEMBER, work) == "write"
    assert vault_role(accounts, _ADMIN, _MAIN) == "owner"


def test_a_missing_account_gets_nothing(accounts: sqlite3.Connection) -> None:
    assert vault_role(accounts, "99", _MAIN) is None
    assert vault_role(accounts, "99", vault_config()) is None


# Over REST. Rules are written straight into the accounts database:
# `vault_role` reads them fresh on every request.


def _rest_rule(vault: Path, username: str, vault_name: str, role: str) -> None:
    """Give `username` the rule `role` on the vault with the key
    `vault_name` (`@main` for the main vault), a vault the app knows."""
    auth_db = sqlite3.connect(vault / ".cerebrum" / "auth.sqlite3")
    try:
        with auth_db:
            auth_db.execute(
                "INSERT INTO vault_rules (vault_id, user_id, role)"
                " SELECT vaults.id, users.id, ? FROM users, vaults"
                " WHERE users.username = ? AND vaults.key = ?"
                " AND vaults.removed_at IS NULL",
                (role, username, vault_name),
            )
    finally:
        auth_db.close()


@pytest.fixture
def no_main_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CEREBRUM_MAIN_VAULT_ACCESS=none`. Request it before `admin` so the
    app is built with it."""
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "none")


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    """`client` signed in as the first account, which is an admin."""
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _refused(response: httpx2.Response) -> None:
    assert (response.status_code, response.json()) == (404, _NOT_FOUND)


def test_a_none_rule_on_main_hides_the_main_vault_from_a_member(
    admin: TestClient, vault: Path
) -> None:
    member = sign_up_member(admin)
    _rest_rule(vault, "member", MAIN_VAULT_KEY, "none")

    _refused(admin.get("/api/notes", headers=member))
    _refused(admin.get("/api/v/default/notes", headers=member))
    assert admin.get("/api/vaults", headers=member).json() == []
    assert admin.get("/api/notes").status_code == 200


def test_a_main_vault_rule_survives_renaming_the_main_vault(
    admin: TestClient, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = sign_up_member(admin)
    _rest_rule(vault, "member", MAIN_VAULT_KEY, "none")
    _refused(admin.get("/api/notes", headers=member))

    monkeypatch.setenv("CEREBRUM_VAULT_NAME", "personal")
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    get_settings.cache_clear()
    with TestClient(create_app()) as renamed:
        _refused(renamed.get("/api/notes", headers=member))
        _refused(renamed.get("/api/v/personal/notes", headers=member))
        as_admin = renamed.get("/api/v/personal/notes", headers=dict(admin.headers))
    get_settings.cache_clear()

    assert as_admin.status_code == 200, as_admin.text


def test_with_no_main_access_a_member_without_a_rule_gets_no_main_vault(
    no_main_access: None, admin: TestClient
) -> None:
    del no_main_access
    member = sign_up_member(admin)

    _refused(admin.get("/api/notes", headers=member))
    assert admin.get("/api/vaults", headers=member).json() == []
    assert admin.get("/api/notes").status_code == 200


def test_with_no_main_access_a_read_rule_on_main_gives_read(
    no_main_access: None, admin: TestClient, vault: Path
) -> None:
    del no_main_access
    member = sign_up_member(admin)
    _rest_rule(vault, "member", MAIN_VAULT_KEY, "read")

    read = admin.get("/api/notes", headers=member)
    write = admin.put("/api/notes/new.md", json={"content": "x"}, headers=member)

    assert read.status_code == 200, read.text
    assert (write.status_code, write.json()) == (
        403,
        {
            **_READ_ONLY,
            "code": "more_access_needed",
        },
    )
    assert not (vault / "new.md").exists()


# AE1 over MCP: an agent account with one rule, the main vault's default
# `none`.


@pytest.fixture
def agent_mcp(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    mcp_caller: Callable[..., None],
) -> Iterator[FastMCP]:
    """The three vaults of `extra_vaults_env`, each holding an `a.md`, as
    seen by an account whose one rule is `write` on `work`."""
    dirs = extra_vaults_env(vault, monkeypatch)
    for name, root in dirs.items():
        _write_note(root, "a.md", f"---\ntitle: {name} A\n---\n{name} body\n")
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "none")
    get_settings.cache_clear()
    _, agent_id = add_accounts(auth_db)
    _rule(auth_db, agent_id, vault_config("work"), "write")
    mcp_caller(agent_id)
    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            yield mcp
    finally:
        get_settings.cache_clear()


def test_an_agent_with_one_rule_lists_one_vault_and_cannot_name_another(
    agent_mcp: FastMCP,
) -> None:
    def error(vault: str | None) -> str:
        args = {"path": "a.md"} | ({"vault": vault} if vault else {})
        result = _call(agent_mcp, "get-note", args, raise_on_error=False)
        assert result.is_error
        return str(result.content[0].text)

    listed = _call(agent_mcp, "list-vaults", {})
    in_work = _call(agent_mcp, "get-note", {"path": "a.md", "vault": "work"})

    assert listed.structured_content is not None
    assert [v["name"] for v in listed.structured_content["result"]] == ["work"]
    assert "work body" in in_work.content[0].text
    assert error("archive").replace("archive", "X") == error("nosuch").replace(
        "nosuch", "X"
    )
    assert error(None) == (
        "You can't use the main vault; pass `vault` "
        "(call list-vaults to see the vaults you can use)"
    )
