"""API tokens that end one day, and tokens for certain vaults only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.accounts.tokens import api_token_hash
from cerebrum.auth_db import AccountsStore, hash_token
from tests.mcp_test_support import issue_test_access_token


@pytest.fixture(name="admin")
def admin_fixture(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> TestClient:
    for name in ("work", "home"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.md").write_text("apple", encoding="utf-8")
    (vault / "main.md").write_text("apple", encoding="utf-8")
    del monkeypatch
    client.headers["Authorization"] = f"Bearer {issue_test_access_token(client)}"
    return client


@pytest.fixture(autouse=True)
def _three_vaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vaults = [{"name": n, "path": str(tmp_path / n)} for n in ("work", "home")]
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(vaults))


def _new(client: TestClient, **body: object) -> dict[str, Any]:
    response = client.post("/api/tokens", json={"name": "t", **body})
    assert response.status_code == 201, response.text
    made: dict[str, Any] = response.json()
    return made


def _as(client: TestClient, token: str, method: str, path: str, **body: object) -> Any:
    return client.request(
        method,
        f"/api{path}",
        headers={"Authorization": f"Bearer {token}"},
        **({"json": body} if body else {}),
    )


def _auth_db(client: TestClient) -> AccountsStore:
    return cast(AccountsStore, cast(FastAPI, client.app).state.auth_db)


def test_a_token_reaches_only_its_vaults(admin: TestClient) -> None:
    made = _new(admin, vaults=["work"])
    token = made["token"]
    assert made["vaults"] == ["work"]
    assert admin.get("/api/tokens").json()[0]["vaults"] == ["work"]

    assert _as(admin, token, "GET", "/v/work/notes/work.md").status_code == 200
    for path in ("/notes/main.md", "/v/home/notes/home.md", "/v/default/notes"):
        assert _as(admin, token, "GET", path).status_code == 404
    listed = _as(admin, token, "GET", "/vaults").json()
    assert [vault["name"] for vault in listed] == ["work"]
    assert listed[0]["manages"] is None
    both = "/search-vaults?q=apple&vault=work&vault=home"
    assert _as(admin, token, "GET", both).status_code == 404
    write = admin.put(
        "/api/v/work/notes/new.md",
        content="x",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert write.status_code == 200


def test_an_admin_s_token_for_one_vault_manages_nothing(admin: TestClient) -> None:
    token = _new(admin, vaults=["work"])["token"]
    for method, path, body in (
        ("GET", "/tokens", {}),
        ("POST", "/tokens", {"name": "x"}),
        ("GET", "/accounts", {}),
        ("POST", "/accounts/agents", {"username": "x", "token_name": "x"}),
        ("GET", "/instance-settings", {}),
        ("PUT", "/instance-settings", {"activity_log": True}),
        ("POST", "/vaults", {"name": "new"}),
        ("GET", "/vaults/work/rules", {}),
        ("PUT", "/vaults/work/review-period", {"review_period_days": 3}),
        ("GET", "/activity", {}),
        ("GET", "/account/identity", {}),
    ):
        answer = _as(admin, token, method, path, **body)
        assert answer.status_code == 403, (method, path, answer.text)
        assert "certain vaults" in answer.json()["detail"], path


def test_a_token_ends_on_its_date(admin: TestClient) -> None:
    made = _new(admin, expires_in_days=30)
    ends = datetime.fromisoformat(made["expires_at"])
    assert timedelta(days=29) < ends - datetime.now(UTC) <= timedelta(days=30)
    assert _as(admin, made["token"], "GET", "/notes").status_code == 200
    # It could make one that outlives it.
    refused = _as(admin, made["token"], "POST", "/tokens", name="x")
    assert (refused.status_code, "end date" in refused.text) == (403, True)

    db = _auth_db(admin)
    with db.writing() as conn:
        conn.execute(
            "UPDATE api_tokens SET expires_at = %s WHERE id = %s",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), made["id"]),
        )
    late = _as(admin, made["token"], "GET", "/notes")
    assert (late.status_code, "expired" in late.json()["detail"]) == (401, True)
    assert admin.get("/api/tokens").json()[0]["expired"] is True


def test_the_instance_caps_how_long_a_token_lasts(admin: TestClient) -> None:
    kept = _new(admin)
    assert (kept["expires_at"], kept["vaults"], kept["expired"]) == (None, None, False)
    assert (
        admin.put("/api/instance-settings", json={"token_max_days": 90}).status_code
        == 200
    )
    for days in ({}, {"expires_in_days": 91}):
        answer = admin.post("/api/tokens", json={"name": "t", **days})
        assert (answer.status_code, "90 days" in answer.text) == (422, True)
    agent = {"username": "bot", "token_name": "t", "vault": "work"}
    assert admin.post("/api/accounts/agents", json=agent).status_code == 422
    agent["expires_in_days"] = 90  # type: ignore[assignment]
    made = admin.post("/api/accounts/agents", json=agent)
    assert made.status_code == 201, made.text
    assert made.json()["expires_at"] is not None
    # A token from before goes on.
    assert _as(admin, kept["token"], "GET", "/notes").status_code == 200


def test_what_is_refused_and_what_is_recorded(admin: TestClient) -> None:
    admin.put("/api/instance-settings", json={"activity_log": True})
    for body, status in (
        ({"vaults": []}, 422),
        ({"vaults": ["nowhere"]}, 404),
        ({"expires_in_days": 0}, 422),
    ):
        answer = admin.post("/api/tokens", json={"name": "t", **body})
        assert answer.status_code == status, answer.text
    _new(admin, vaults=["work", "default", "work"], expires_in_days=2)
    entry = admin.get("/api/activity").json()["entries"][0]
    assert entry["action"] == "token-created"
    assert entry["detail"]["vaults"] == ["default", "work"]
    assert entry["detail"]["expires_at"]


def test_a_vault_that_is_replaced_is_not_reached(admin: TestClient) -> None:
    made = _new(admin, vaults=["work"])
    db = _auth_db(admin)
    # As at a start where `work` is another folder: a new identity, one name.
    with db.writing() as conn:
        conn.execute(
            "UPDATE vaults SET removed_at = '2026-12-25' WHERE key = 'work'",
        )
        conn.execute(
            "INSERT INTO vaults (key, source, created_at)"
            " VALUES ('work', 'env', '2026-12-25')"
        )
    assert _as(admin, made["token"], "GET", "/v/work/notes").status_code == 404
    assert admin.get("/api/tokens").json()[0]["vaults"] == []


def test_an_older_version_never_knows_a_limited_token(admin: TestClient) -> None:
    for limits in ({"vaults": ["work"], "read_only": True}, {"expires_in_days": 1}):
        token = _new(admin, **limits)["token"]
        assert token.startswith("li_cbm_pat_")
        assert api_token_hash(token) != hash_token(token)


def test_a_token_that_ends_sets_up_nothing_that_would_outlive_it(
    admin: TestClient,
) -> None:
    token = _new(admin, expires_in_days=1)["token"]
    me = admin.get("/api/accounts").json()[0]["id"]
    changes: list[tuple[str, str, dict[str, object]]] = [
        ("POST", "/invites", {}),
        ("POST", "/accounts/agents", {"username": "bot", "token_name": "t"}),
        ("POST", f"/accounts/{me}/tokens", {"name": "t"}),
        ("POST", f"/accounts/{me}/deactivate", {}),
        ("PUT", f"/vault-rules/{me}/work", {"role": "owner"}),
        ("PUT", f"/vaults/work/rules/{me}", {"role": "owner"}),
        ("PUT", "/instance-settings", {"token_max_days": 0}),
        ("PUT", "/vaults/work/preferences", {"home_note": "work"}),
        ("POST", "/vaults", {"name": "new"}),
        ("DELETE", "/account/identity", {}),
        (
            "POST",
            "/account/password",
            {"current_password": "a", "new_password": "b"},
        ),
    ]
    for method, path, body in changes:
        refused = _as(admin, token, method, path, **body)
        assert refused.status_code == 403, (path, refused.text)
        assert "end date" in refused.json()["detail"], path
    for path in ("/accounts", "/tokens", "/instance-settings", "/activity"):
        assert _as(admin, token, "GET", path).status_code == 200, path
