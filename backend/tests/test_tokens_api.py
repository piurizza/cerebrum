from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from cerebrum.accounts.service import NO_PASSWORD_HASH, User
from cerebrum.accounts.sessions import issue_session
from cerebrum.accounts.tokens import api_token_hash
from cerebrum.auth_db import hash_token
from tests.mcp_test_support import issue_test_access_token

_PASSWORD = "correct horse battery staple"

# A second `PasswordHasher` instance purely for test setup (inserting a
# second account directly, bypassing `/api/auth/register`'s invite-token
# requirement -- invite generation isn't wired up until a later unit),
# mirroring `test_auth_api.py`'s own `_insert_user()`/`_password_hasher`.
_password_hasher = PasswordHasher()


def _create_token(
    client: TestClient, name: str = "laptop", **fields: object
) -> dict[str, object]:
    response = client.post("/api/tokens", json={"name": name, **fields})
    assert response.status_code == 201, response.text
    return dict(response.json())


def _issue_token_for_a_second_user(client: TestClient, username: str) -> str:
    """`issue_test_access_token()` (`mcp_test_support.py`) only works for
    *reusing* one username against a given vault -- past the very first
    account, `/api/auth/register` requires a real invite (not wired up
    until a later unit), so a second, genuinely distinct username 400s at
    registration. Insert the second account directly (mirroring
    `test_auth_api.py`'s `_insert_user()`), then log in for real to get a
    live access token."""
    auth_db: sqlite3.Connection = client.app.state.auth_db
    with auth_db:
        auth_db.execute(
            """
            INSERT INTO users (username, password_hash, is_admin, is_active, created_at)
            VALUES (?, ?, 0, 1, ?)
            """,
            (username, _password_hasher.hash(_PASSWORD), datetime.now(UTC).isoformat()),
        )
    login_response = client.post(
        "/api/auth/login", json={"username": username, "password": _PASSWORD}
    )
    assert login_response.status_code == 200, login_response.text
    return str(login_response.json()["access_token"])


def test_post_tokens_returns_plaintext_once_with_metadata(
    authenticated_client: TestClient,
) -> None:
    body = _create_token(authenticated_client, "laptop")

    assert isinstance(body["token"], str) and body["token"]
    assert body["name"] == "laptop"
    assert body["revoked"] is False
    assert body["last_used_at"] is None
    assert body["read_only"] is False
    assert isinstance(body["id"], int)


def test_created_token_authenticates_against_a_protected_route(
    authenticated_client: TestClient,
) -> None:
    body = _create_token(authenticated_client)
    plaintext = body["token"]

    response = authenticated_client.get(
        "/api/notes", headers={"Authorization": f"Bearer {plaintext}"}
    )

    assert response.status_code == 200


def test_get_tokens_lists_only_the_calling_accounts_own_tokens(
    client: TestClient,
) -> None:
    alice_token = issue_test_access_token(client, username="alice")
    _create_token(_with_bearer(client, alice_token), "alice-token")

    bob_token = _issue_token_for_a_second_user(client, "bob")
    _create_token(_with_bearer(client, bob_token), "bob-token")

    response = client.get(
        "/api/tokens", headers={"Authorization": f"Bearer {bob_token}"}
    )
    assert response.status_code == 200
    names = {row["name"] for row in response.json()}
    assert names == {"bob-token"}


def test_get_tokens_response_has_no_hash_or_plaintext_field(
    authenticated_client: TestClient,
) -> None:
    _create_token(authenticated_client)

    response = authenticated_client.get("/api/tokens")

    assert response.status_code == 200
    [row] = response.json()
    assert "token" not in row
    assert "token_hash" not in row


def test_delete_token_returns_204_and_invalidates_it_immediately(
    authenticated_client: TestClient,
) -> None:
    body = _create_token(authenticated_client)
    plaintext = body["token"]
    token_id = body["id"]

    delete_response = authenticated_client.delete(f"/api/tokens/{token_id}")
    assert delete_response.status_code == 204

    reuse_response = authenticated_client.get(
        "/api/notes", headers={"Authorization": f"Bearer {plaintext}"}
    )
    assert reuse_response.status_code == 401


def test_delete_token_belonging_to_another_account_returns_404(
    client: TestClient,
) -> None:
    alice_token = issue_test_access_token(client, username="alice")
    alice_body = _create_token(_with_bearer(client, alice_token), "alice-token")

    bob_token = _issue_token_for_a_second_user(client, "bob")
    response = client.delete(
        f"/api/tokens/{alice_body['id']}",
        headers={"Authorization": f"Bearer {bob_token}"},
    )

    assert response.status_code == 404

    # Alice's token is unaffected by Bob's failed attempt.
    still_works = client.get(
        "/api/notes", headers={"Authorization": f"Bearer {alice_body['token']}"}
    )
    assert still_works.status_code == 200


def test_post_tokens_rejects_missing_credential(client: TestClient) -> None:
    response = client.post("/api/tokens", json={"name": "laptop"})
    assert response.status_code == 401


def test_get_tokens_rejects_missing_credential(client: TestClient) -> None:
    response = client.get("/api/tokens")
    assert response.status_code == 401


def test_delete_tokens_rejects_missing_credential(client: TestClient) -> None:
    response = client.delete("/api/tokens/1")
    assert response.status_code == 401


def test_last_used_at_updated_after_a_successful_authenticated_request(
    authenticated_client: TestClient,
) -> None:
    body = _create_token(authenticated_client)
    plaintext = body["token"]
    token_id = body["id"]

    authenticated_client.get(
        "/api/notes", headers={"Authorization": f"Bearer {plaintext}"}
    )

    auth_db: sqlite3.Connection = authenticated_client.app.state.auth_db
    row = auth_db.execute(
        "SELECT last_used_at FROM api_tokens WHERE id = ?", (token_id,)
    ).fetchone()
    assert row["last_used_at"] is not None


def _with_bearer(client: TestClient, token: str) -> TestClient:
    """`client`'s default `Authorization` header is swapped for `token`'s,
    for the duration of the caller's own request -- used where a single
    `client` needs to act as two distinct accounts in one test (unlike
    `authenticated_client`, which is pinned to one account for the whole
    test), mirroring `conftest.py`'s `authenticated_client` fixture's own
    approach of setting the header directly on `client.headers`."""
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_read_only_token_cannot_mint_a_token(
    authenticated_client: TestClient,
) -> None:
    read_only = _create_token(authenticated_client, "assistant", read_only=True)

    response = authenticated_client.post(
        "/api/tokens",
        json={"name": "escalated"},
        headers={"Authorization": f"Bearer {read_only['token']}"},
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/tokens"), ("DELETE", "/api/tokens/{id}")],
)
def test_read_only_token_cannot_list_or_revoke_tokens(
    authenticated_client: TestClient, method: str, path: str
) -> None:
    read_only = _create_token(authenticated_client, "assistant", read_only=True)

    response = authenticated_client.request(
        method,
        path.format(id=read_only["id"]),
        headers={"Authorization": f"Bearer {read_only['token']}"},
    )

    assert response.status_code == 403
    still_listed = authenticated_client.get("/api/tokens").json()
    assert [row["revoked"] for row in still_listed] == [False]


def test_listing_shows_which_tokens_are_read_only(
    authenticated_client: TestClient,
) -> None:
    _create_token(authenticated_client, "full")
    _create_token(authenticated_client, "assistant", read_only=True)

    rows = authenticated_client.get("/api/tokens").json()

    assert {row["name"]: row["read_only"] for row in rows} == {
        "full": False,
        "assistant": True,
    }


def _stored_hash(client: TestClient, token_id: object) -> str:
    auth_db: sqlite3.Connection = client.app.state.auth_db
    row = auth_db.execute(
        "SELECT token_hash FROM api_tokens WHERE id = ?", (token_id,)
    ).fetchone()
    return str(row["token_hash"])


def test_a_persons_full_token_keeps_the_plain_hash(
    authenticated_client: TestClient,
) -> None:
    """Unchanged from v0.6.0, so a downgrade keeps a person's full token
    working."""
    body = _create_token(authenticated_client)

    assert str(body["token"]).startswith("cbm_pat_")
    assert _stored_hash(authenticated_client, body["id"]) == hash_token(
        str(body["token"])
    )


def test_a_read_only_token_is_stored_where_v060_cannot_find_it(
    authenticated_client: TestClient,
) -> None:
    """KTD17: v0.6.0 looks a token up by its plain hash, finds no row, and
    refuses it instead of giving it full access."""
    body = _create_token(authenticated_client, "assistant", read_only=True)
    token = str(body["token"])

    assert token.startswith("ro_")
    stored = _stored_hash(authenticated_client, body["id"])
    assert stored != hash_token(token)
    assert stored == api_token_hash(token)


def _agent_session(client: TestClient, *, linked: bool = False) -> str:
    """A session access token for an account with no password -- an agent
    account, or with `linked` a provider account. Neither can reach a
    session through a password, so the session is minted directly."""
    auth_db: sqlite3.Connection = client.app.state.auth_db
    created_at = datetime.now(UTC).isoformat()
    with auth_db:
        cursor = auth_db.execute(
            """
            INSERT INTO users (username, password_hash, is_admin, is_active, created_at)
            VALUES ('agent', ?, 0, 1, ?)
            """,
            (NO_PASSWORD_HASH, created_at),
        )
        user_id = int(cursor.lastrowid or 0)
        if linked:
            auth_db.execute(
                """
                INSERT INTO oidc_identities (issuer, subject, user_id, created_at)
                VALUES ('https://id.example', 'agent-subject', ?, ?)
                """,
                (user_id, created_at),
            )
    user = User(
        id=user_id,
        username="agent",
        is_admin=False,
        is_active=True,
        created_at=created_at,
    )
    access_token, _ = issue_session(user, auth_db)
    return access_token


def test_an_account_that_cannot_sign_in_mints_an_agent_token(
    client: TestClient,
) -> None:
    """KTD17: a full token for an agent account is stored out of v0.6.0's
    reach too, since v0.6.0 would ignore the account's vault rules."""
    agent = _with_bearer(client, _agent_session(client))

    body = _create_token(agent, "agent-token")
    token = str(body["token"])

    assert token.startswith("ag_")
    assert body["read_only"] is False
    stored = _stored_hash(agent, body["id"])
    assert stored != hash_token(token)
    assert stored == api_token_hash(token)
    still_works = client.get("/api/notes", headers={"Authorization": f"Bearer {token}"})
    assert still_works.status_code == 200


def test_an_agent_accounts_read_only_token_is_a_read_only_one(
    client: TestClient,
) -> None:
    agent = _with_bearer(client, _agent_session(client))

    body = _create_token(agent, "agent-token", read_only=True)

    assert str(body["token"]).startswith("ro_")


def test_a_provider_accounts_token_is_a_persons_token(client: TestClient) -> None:
    """KTD6: a provider account has no password either, but it can sign
    in, so its token is an ordinary one."""
    person = _with_bearer(client, _agent_session(client, linked=True))

    body = _create_token(person, "laptop")

    assert str(body["token"]).startswith("cbm_pat_")
