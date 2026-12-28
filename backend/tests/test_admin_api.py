from __future__ import annotations

from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.admin import AGENT_TOKENS_ONLY
from cerebrum.accounts.service import NO_PASSWORD_HASH
from cerebrum.auth_db import AccountsStore, one
from tests.accounts_sql import run
from tests.mcp_test_support import issue_test_access_token

_PASSWORD = "correct horse battery staple"


def _create_invite(client: TestClient, admin_token: str) -> str:
    response = client.post(
        "/api/invites", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


def _register_via_invite(
    client: TestClient, invite_token: str, username: str
) -> dict[str, object]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": _PASSWORD, "token": invite_token},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def _login(client: TestClient, username: str) -> str:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": _PASSWORD}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


def _register_and_log_in_second_account(
    client: TestClient, admin_token: str, username: str = "second-user"
) -> tuple[dict[str, object], str]:
    """Registers a genuinely non-admin second account through the real
    admin-invite HTTP path this unit adds, then logs it in. Returns the
    `register` response body (which includes the new account's `id`) and
    a live access token for it."""
    invite_token = _create_invite(client, admin_token)
    account = _register_via_invite(client, invite_token, username)
    access_token = _login(client, username)
    return account, access_token


def test_non_admin_cannot_create_invite(client: TestClient) -> None:
    admin_token = issue_test_access_token(client)
    _, non_admin_token = _register_and_log_in_second_account(client, admin_token)

    response = client.post(
        "/api/invites", headers={"Authorization": f"Bearer {non_admin_token}"}
    )

    assert response.status_code == 403


def test_non_admin_cannot_deactivate_an_account(client: TestClient) -> None:
    admin_token = issue_test_access_token(client)
    target_account, non_admin_token = _register_and_log_in_second_account(
        client, admin_token
    )

    response = client.post(
        f"/api/accounts/{target_account['id']}/deactivate",
        headers={"Authorization": f"Bearer {non_admin_token}"},
    )

    assert response.status_code == 403


def test_admin_generated_invite_registers_an_account_and_is_single_use(
    client: TestClient,
) -> None:
    admin_token = issue_test_access_token(client)
    invite_token = _create_invite(client, admin_token)

    first = client.post(
        "/api/auth/register",
        json={
            "username": "invited-once",
            "password": _PASSWORD,
            "token": invite_token,
        },
    )
    assert first.status_code == 201, first.text
    assert first.json()["is_admin"] is False

    second = client.post(
        "/api/auth/register",
        json={
            "username": "invited-twice",
            "password": _PASSWORD,
            "token": invite_token,
        },
    )
    assert second.status_code == 400


def test_deactivate_invalidates_session_and_api_tokens_on_their_next_use(
    client: TestClient,
) -> None:
    admin_token = issue_test_access_token(client)
    target_account, target_token = _register_and_log_in_second_account(
        client, admin_token
    )
    target_headers = {"Authorization": f"Bearer {target_token}"}
    assert client.get("/api/notes", headers=target_headers).status_code == 200

    api_token_1 = client.post(
        "/api/tokens", json={"name": "phone"}, headers=target_headers
    ).json()["token"]
    api_token_2 = client.post(
        "/api/tokens", json={"name": "laptop"}, headers=target_headers
    ).json()["token"]

    deactivate_response = client.post(
        f"/api/accounts/{target_account['id']}/deactivate",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert deactivate_response.status_code == 204

    assert client.get("/api/notes", headers=target_headers).status_code == 401
    assert (
        client.get(
            "/api/notes", headers={"Authorization": f"Bearer {api_token_1}"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/notes", headers={"Authorization": f"Bearer {api_token_2}"}
        ).status_code
        == 401
    )


def test_admin_cannot_deactivate_their_own_account_via_http(
    client: TestClient,
) -> None:
    admin_token = issue_test_access_token(client)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    # `issue_test_access_token()` doesn't return the account id -- read it
    # straight from the just-created row rather than adding a new
    # "whoami" endpoint just for this test.
    auth_db = client.app.state.auth_db
    admin_id = run(
        auth_db, "SELECT id FROM users WHERE username = 'mcp-test-user'"
    ).fetchone()["id"]

    response = client.post(
        f"/api/accounts/{admin_id}/deactivate", headers=admin_headers
    )

    assert response.status_code == 403
    assert client.get("/api/notes", headers=admin_headers).status_code == 200


def test_post_invites_rejects_missing_credential(client: TestClient) -> None:
    response = client.post("/api/invites")
    assert response.status_code == 401


def test_post_deactivate_rejects_missing_credential(client: TestClient) -> None:
    response = client.post("/api/accounts/1/deactivate")
    assert response.status_code == 401


def test_non_admin_cannot_list_accounts(client: TestClient) -> None:
    admin_token = issue_test_access_token(client)
    _, non_admin_token = _register_and_log_in_second_account(client, admin_token)

    response = client.get(
        "/api/accounts", headers={"Authorization": f"Bearer {non_admin_token}"}
    )

    assert response.status_code == 403


def test_get_accounts_rejects_missing_credential(client: TestClient) -> None:
    response = client.get("/api/accounts")
    assert response.status_code == 401


def test_admin_lists_accounts_with_metadata_only(client: TestClient) -> None:
    admin_token = issue_test_access_token(client)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    target_account, _ = _register_and_log_in_second_account(
        client, admin_token, username="listed-user"
    )

    response = client.get("/api/accounts", headers=admin_headers)

    assert response.status_code == 200, response.text
    accounts = response.json()
    usernames = {account["username"] for account in accounts}
    assert "mcp-test-user" in usernames
    assert "listed-user" in usernames

    target = next(
        account for account in accounts if account["id"] == target_account["id"]
    )
    assert target["is_admin"] is False
    assert target["is_active"] is True
    assert target["can_sign_in"] is True
    assert set(target.keys()) == {
        "id",
        "username",
        "is_admin",
        "is_active",
        "can_sign_in",
        "responsible_user_id",
        "has_password",
        "is_erased",
    }
    assert target["responsible_user_id"] is None


# Agent accounts (KTD6) and the account-scoped token routes (KTD7).


def _admin_headers(client: TestClient) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_test_access_token(client)}"}


def _create_agent(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    response = client.post(
        "/api/accounts/agents",
        json={"username": "agent", "token_name": "first", "vault": "default"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def _accounts_by_name(
    client: TestClient, headers: dict[str, str]
) -> dict[str, dict[str, Any]]:
    response = client.get("/api/accounts", headers=headers)
    assert response.status_code == 200, response.text
    return {account["username"]: account for account in response.json()}


def test_an_agent_account_cannot_sign_in_with_a_password(client: TestClient) -> None:
    headers = _admin_headers(client)
    _create_agent(client, headers)

    for password in (_PASSWORD, "", "!no-password"):
        response = client.post(
            "/api/auth/login", json={"username": "agent", "password": password}
        )
        assert response.status_code == 401, password
    assert _accounts_by_name(client, headers)["agent"]["can_sign_in"] is False


def _kinds(client: TestClient) -> dict[str, str]:
    db: AccountsStore = client.app.state.auth_db
    return {row[0]: row[1] for row in run(db, "SELECT username, kind FROM users")}


def test_each_way_to_make_an_account_sets_its_kind(client: TestClient) -> None:
    headers = _admin_headers(client)
    _create_agent(client, headers)
    invite = client.post("/api/invites", headers=headers).json()["token"]
    registered = client.post(
        "/api/auth/register",
        json={"username": "member", "password": _PASSWORD, "token": invite},
    )
    assert registered.status_code == 201, registered.text

    # The first account (setup token), an invited one, and the agent.
    assert _kinds(client) == {
        "mcp-test-user": "person",
        "member": "person",
        "agent": "agent",
    }


def test_an_account_without_a_kind_is_refused_by_the_database(
    client: TestClient,
) -> None:
    db: AccountsStore = client.app.state.auth_db
    with pytest.raises(psycopg.IntegrityError):
        run(
            db,
            "INSERT INTO users (username, password_hash, created_at, kind)"
            " VALUES ('x', 'h', now(), NULL)",
        )


def test_a_provider_account_without_a_password_can_sign_in(client: TestClient) -> None:
    headers = _admin_headers(client)
    auth_db = client.app.state.auth_db
    with auth_db.writing() as conn:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, created_at, kind)"
            " VALUES ('provider-user', %s, now(), 'person') RETURNING id",
            (NO_PASSWORD_HASH,),
        )
        conn.execute(
            "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
            " VALUES ('https://idp.example', 'sub-1', %s, now())",
            (one(cursor)["id"],),
        )

    assert _accounts_by_name(client, headers)["provider-user"]["can_sign_in"] is True


def test_an_admin_lists_and_revokes_a_persons_tokens_but_cannot_mint_one(
    client: TestClient,
) -> None:
    admin_token = issue_test_access_token(client)
    headers = {"Authorization": f"Bearer {admin_token}"}
    person, person_session = _register_and_log_in_second_account(client, admin_token)
    minted = client.post(
        "/api/tokens",
        json={"name": "laptop"},
        headers={"Authorization": f"Bearer {person_session}"},
    ).json()
    person_token = {"Authorization": f"Bearer {minted['token']}"}
    assert client.get("/api/notes", headers=person_token).status_code == 200

    listed = client.get(f"/api/accounts/{person['id']}/tokens", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [(t["id"], t["name"], t["created_by"]) for t in listed.json()] == [
        (minted["id"], "laptop", None)
    ]

    refused = client.post(
        f"/api/accounts/{person['id']}/tokens", json={"name": "x"}, headers=headers
    )
    assert refused.status_code == 403
    assert refused.json()["detail"] == AGENT_TOKENS_ONLY

    revoked = client.delete(
        f"/api/accounts/{person['id']}/tokens/{minted['id']}", headers=headers
    )
    assert revoked.status_code == 204
    assert client.get("/api/notes", headers=person_token).status_code == 401
    again = client.delete(
        f"/api/accounts/{person['id']}/tokens/{minted['id']}", headers=headers
    )
    assert again.status_code == 404


def test_an_admin_minted_agent_token_names_the_admin(client: TestClient) -> None:
    headers = _admin_headers(client)
    agent_id = _create_agent(client, headers)["account"]["id"]
    admin_id = _accounts_by_name(client, headers)["mcp-test-user"]["id"]

    minted = client.post(
        f"/api/accounts/{agent_id}/tokens",
        json={"name": "second", "read_only": True},
        headers=headers,
    )

    assert minted.status_code == 201, minted.text
    assert minted.json()["token"].startswith("ro_")
    listed = client.get(f"/api/accounts/{agent_id}/tokens", headers=headers).json()
    assert [(t["name"], t["read_only"], t["created_by"]) for t in listed] == [
        ("second", True, admin_id),
        ("first", False, admin_id),
    ]


def test_account_token_routes_answer_404_for_an_unknown_account(
    client: TestClient,
) -> None:
    headers = _admin_headers(client)

    responses = [
        client.get("/api/accounts/999/tokens", headers=headers),
        client.post("/api/accounts/999/tokens", json={"name": "x"}, headers=headers),
        client.delete("/api/accounts/999/tokens/1", headers=headers),
    ]

    assert [response.status_code for response in responses] == [404, 404, 404]


def test_deactivating_an_agent_revokes_its_tokens(client: TestClient) -> None:
    headers = _admin_headers(client)
    created = _create_agent(client, headers)
    agent_token = {"Authorization": f"Bearer {created['token']}"}
    assert client.get("/api/notes", headers=agent_token).status_code == 200

    deactivated = client.post(
        f"/api/accounts/{created['account']['id']}/deactivate", headers=headers
    )

    assert deactivated.status_code == 204
    assert client.get("/api/notes", headers=agent_token).status_code == 401
    listed = client.get(
        f"/api/accounts/{created['account']['id']}/tokens", headers=headers
    ).json()
    assert [t["revoked"] for t in listed] == [True]
    refused = client.post(
        f"/api/accounts/{created['account']['id']}/tokens",
        json={"name": "x"},
        headers=headers,
    )
    assert refused.status_code == 403
    assert refused.json()["detail"] == "This account is deactivated"
    after = client.get(
        f"/api/accounts/{created['account']['id']}/tokens", headers=headers
    ).json()
    assert len(after) == len(listed)


def test_an_agent_made_admin_never_counts_as_an_admin_who_can_sign_in(
    client: TestClient,
) -> None:
    headers = _admin_headers(client)
    created = _create_agent(client, headers)
    auth_db = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute(
            "UPDATE users SET is_admin = true WHERE id = %s",
            (created["account"]["id"],),
        )
    admin_id = _accounts_by_name(client, headers)["mcp-test-user"]["id"]

    # The agent's token now reaches admin routes, but it cannot remove the
    # last admin who can sign in with a password.
    response = client.post(
        f"/api/accounts/{admin_id}/deactivate",
        headers={"Authorization": f"Bearer {created['token']}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == (
        "cannot deactivate the last admin who can sign in with a password"
    )
    assert client.get("/api/notes", headers=headers).status_code == 200
