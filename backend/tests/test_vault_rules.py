"""The admin API for vault rules (`/api/vault-rules`), agent accounts made
for one vault (AE8) and `GET /api/instance-settings` -- and that a
member's vaults follow each rule an admin sets."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.accounts.vault_identity import reconcile_vaults
from cerebrum.accounts.vault_rules import list_vault_rules
from cerebrum.auth_db import AccountsStore
from tests.accounts_sql import run
from tests.mcp_test_support import call_tool_over_http, issue_test_access_token
from tests.test_vault_routes import sign_up_member, vault_config
from tests.vault_rows import add_rule


@pytest.fixture
def hr_vault(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An extra vault `hr` beside the main one. Request it before `client`
    so the app is built with it."""
    del vault
    hr = tmp_path / "hr"
    hr.mkdir()
    (hr / "policy.md").write_text("---\ntitle: Policy\n---\nhr body\n", "utf-8")
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps([{"name": "hr", "path": str(hr)}]))
    return hr


@pytest.fixture
def admin(hr_vault: Path, client: TestClient) -> TestClient:
    """`client` signed in as the first account, which is an admin."""
    del hr_vault
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _account_id(admin: TestClient, username: str) -> int:
    accounts = admin.get("/api/accounts").json()
    return int(next(a["id"] for a in accounts if a["username"] == username))


def _vaults(admin: TestClient, headers: dict[str, str]) -> list[tuple[str, str]]:
    response = admin.get("/api/vaults", headers=headers)
    assert response.status_code == 200, response.text
    return [(v["name"], v["role"]) for v in response.json()]


def _put_rule(admin: TestClient, user_id: int, vault: str, role: str) -> None:
    response = admin.put(f"/api/vault-rules/{user_id}/{vault}", json={"role": role})
    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": user_id, "vault": vault, "role": role}


def test_a_members_vaults_follow_each_rule_an_admin_sets_and_removes(
    admin: TestClient,
) -> None:
    member = sign_up_member(admin)
    member_id = _account_id(admin, "member")
    assert _vaults(admin, member) == [("default", "write")]

    _put_rule(admin, member_id, "hr", "write")
    assert _vaults(admin, member) == [("default", "write"), ("hr", "write")]

    _put_rule(admin, member_id, "hr", "read")
    _put_rule(admin, member_id, "default", "none")
    assert _vaults(admin, member) == [("hr", "read")]
    assert admin.get("/api/vault-rules").json() == [
        {"user_id": member_id, "vault": "default", "role": "none"},
        {"user_id": member_id, "vault": "hr", "role": "read"},
    ]

    assert admin.delete(f"/api/vault-rules/{member_id}/hr").status_code == 204
    assert _vaults(admin, member) == []
    assert admin.delete(f"/api/vault-rules/{member_id}/default").status_code == 204
    assert _vaults(admin, member) == [("default", "write")]
    assert admin.get("/api/vault-rules").json() == []


def test_the_main_vaults_rule_is_stored_under_the_reserved_key(
    admin: TestClient,
) -> None:
    sign_up_member(admin)
    member_id = _account_id(admin, "member")

    _put_rule(admin, member_id, "default", "read")

    auth_db: AccountsStore = admin.app.state.auth_db
    rows = run(
        auth_db,
        "SELECT vaults.key FROM vault_rules"
        " JOIN vaults ON vaults.id = vault_rules.vault_id",
    ).fetchall()
    assert [row["key"] for row in rows] == [MAIN_VAULT_KEY]


def test_removing_a_rule_that_is_not_there_is_no_error(admin: TestClient) -> None:
    assert admin.delete("/api/vault-rules/1/gone").status_code == 204


@pytest.mark.parametrize(
    ("path", "role", "status"),
    [
        ("{member}/nosuch", "read", 404),
        (f"{{member}}/{MAIN_VAULT_KEY}", "read", 404),
        ("999/hr", "read", 404),
        ("{member}/hr", "admin", 422),
    ],
    ids=["unknown-vault", "reserved-key", "unknown-account", "unknown-role"],
)
def test_a_rule_needs_a_served_vault_a_known_account_and_a_known_role(
    admin: TestClient, path: str, role: str, status: int
) -> None:
    sign_up_member(admin)
    member_id = _account_id(admin, "member")

    response = admin.put(
        f"/api/vault-rules/{path.format(member=member_id)}", json={"role": role}
    )

    assert response.status_code == status, response.text
    assert admin.get("/api/vault-rules").json() == []


def test_the_reserved_key_cannot_be_deleted_by_name(admin: TestClient) -> None:
    sign_up_member(admin)
    member_id = _account_id(admin, "member")
    _put_rule(admin, member_id, "default", "none")

    response = admin.delete(f"/api/vault-rules/{member_id}/{MAIN_VAULT_KEY}")

    assert response.status_code == 404
    assert len(admin.get("/api/vault-rules").json()) == 1


def test_a_vault_the_main_vault_took_the_name_of_is_not_listed(
    auth_db: AccountsStore,
) -> None:
    """An extra vault `personal` that left `CEREBRUM_VAULTS` before the main
    vault was renamed to `personal` is retired when the server next starts:
    listing its rule beside the main vault's own would show two rules for
    one vault."""
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at)"
            " VALUES (2, 'member', 'x', now())"
        )
    old = replace(vault_config("personal"), root=Path("/was/an/extra"))
    reconcile_vaults(auth_db, [vault_config(is_default=True), old])
    add_rule(auth_db, 2, "personal", "none")
    add_rule(auth_db, 2, "work", "write")
    reconcile_vaults(auth_db, [vault_config("personal", is_default=True)])
    add_rule(auth_db, 2, MAIN_VAULT_KEY, "read")

    rules = list_vault_rules(auth_db, "personal")

    assert [(r.vault, r.role) for r in rules] == [
        ("personal", "read"),
        ("work", "write"),
    ]


# Every new admin route refuses a non-admin.

_ADMIN_ROUTES = [
    ("GET", "/api/vault-rules", None),
    ("PUT", "/api/vault-rules/1/hr", {"role": "read"}),
    ("DELETE", "/api/vault-rules/1/hr", None),
    (
        "POST",
        "/api/accounts/agents",
        {"username": "bot", "token_name": "t", "vault": "hr"},
    ),
    ("GET", "/api/accounts/1/tokens", None),
    ("POST", "/api/accounts/1/tokens", {"name": "t"}),
    ("DELETE", "/api/accounts/1/tokens/1", None),
    ("GET", "/api/instance-settings", None),
]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    _ADMIN_ROUTES,
    ids=[f"{method} {path}" for method, path, _ in _ADMIN_ROUTES],
)
def test_a_non_admin_is_refused_every_new_admin_route(
    admin: TestClient, method: str, path: str, body: dict[str, object] | None
) -> None:
    member = sign_up_member(admin)

    response = admin.request(method, path, json=body, headers=member)

    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "Admin privileges required"


# `GET /api/instance-settings`.


def _without_fields(body: dict[str, object]) -> dict[str, object]:
    """The instance settings without the per-field metadata and the server's
    zone, which `test_instance_settings_api.py` and `test_settings_fallback.py`
    cover."""
    return {
        key: value
        for key, value in body.items()
        if key not in ("fields", "server_timezone")
    }


def test_instance_settings_report_the_default_main_vault_access(
    admin: TestClient,
) -> None:
    response = admin.get("/api/instance-settings")

    assert response.status_code == 200, response.text
    assert _without_fields(response.json()) == {
        "main_vault_access": "write",
        "main_vault_access_env_var": None,
        "main_vault_access_fallback": "write",
        "activity_log": False,
        "activity_retention_days": None,
        "vaults_dir": "",
        "vaults_dir_not_mounted": False,
        "admins_use_every_vault": True,
    }


@pytest.fixture
def read_main_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CEREBRUM_MAIN_VAULT_ACCESS=read`. Request it before `client` so the
    app is built with it."""
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "read")


def test_instance_settings_report_the_configured_main_vault_access(
    read_main_access: None, client: TestClient
) -> None:
    del read_main_access
    token = issue_test_access_token(client)

    response = client.get(
        "/api/instance-settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert _without_fields(response.json()) == {
        "main_vault_access": "read",
        "main_vault_access_env_var": "CEREBRUM_MAIN_VAULT_ACCESS",
        "main_vault_access_fallback": "read",
        "activity_log": False,
        "activity_retention_days": None,
        "vaults_dir": "",
        "vaults_dir_not_mounted": False,
        "admins_use_every_vault": True,
    }


# AE8: an agent account made for one vault.


def _create_agent(admin: TestClient, **fields: object) -> dict[str, object]:
    body = {"username": "agent-hr", "token_name": "hr-bot", **fields}
    response = admin.post("/api/accounts/agents", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


def _list_vaults_over_mcp(admin: TestClient, token: str) -> list[str]:
    result = call_tool_over_http(admin, token, "list-vaults", {})
    assert not result["isError"], result
    return [vault["name"] for vault in result["structuredContent"]["result"]]


def test_an_agent_made_for_hr_lists_only_hr_over_mcp(admin: TestClient) -> None:
    created = _create_agent(admin, vault="hr")
    token = str(created["token"])

    assert token.startswith("ag_cbm_pat_")
    assert _list_vaults_over_mcp(admin, token) == ["hr"]
    bearer = {"Authorization": f"Bearer {token}"}
    assert _vaults(admin, bearer) == [("hr", "write")]
    written = admin.put(
        "/api/v/hr/notes/new.md", json={"content": "from the agent"}, headers=bearer
    )
    assert written.status_code in (200, 201), written.text
    agent_id = _account_id(admin, "agent-hr")
    assert admin.get("/api/vault-rules").json() == [
        {"user_id": agent_id, "vault": "default", "role": "none"},
        {"user_id": agent_id, "vault": "hr", "role": "write"},
    ]


def test_an_agent_made_for_the_main_vault_gets_no_none_rule(
    admin: TestClient,
) -> None:
    created = _create_agent(admin, vault="default", role="read", read_only=True)
    token = str(created["token"])

    assert token.startswith("ro_cbm_pat_")
    assert created["read_only"] is True
    assert _list_vaults_over_mcp(admin, token) == ["default"]
    agent_id = _account_id(admin, "agent-hr")
    assert admin.get("/api/vault-rules").json() == [
        {"user_id": agent_id, "vault": "default", "role": "read"},
    ]
    notes = admin.get("/api/notes", headers={"Authorization": f"Bearer {token}"})
    assert notes.status_code == 200, notes.text


def test_creating_an_agent_returns_the_account_and_the_minting_admin(
    admin: TestClient,
) -> None:
    created = _create_agent(admin, vault="hr")
    admin_id = _account_id(admin, "mcp-test-user")

    assert created["created_by"] == admin_id
    assert created["account"] == {
        "id": _account_id(admin, "agent-hr"),
        "username": "agent-hr",
        "is_admin": False,
        "is_active": True,
        "can_sign_in": False,
        "responsible_user_id": admin_id,
        "has_password": False,
        "is_erased": False,
    }


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"username": "mcp-test-user", "vault": "hr"}, 409),
        ({"vault": "nosuch"}, 404),
        ({}, 422),
    ],
    ids=["taken-username", "unknown-vault", "missing-vault"],
)
def test_a_refused_agent_creation_creates_nothing(
    admin: TestClient, fields: dict[str, object], status: int
) -> None:
    auth_db: AccountsStore = admin.app.state.auth_db

    def counts() -> list[int]:
        return [
            run(auth_db, f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("users", "vault_rules", "api_tokens")
        ]

    before = counts()
    body = {"username": "agent-hr", "token_name": "hr-bot", **fields}

    response = admin.post("/api/accounts/agents", json=body)

    assert response.status_code == status, response.text
    assert counts() == before
