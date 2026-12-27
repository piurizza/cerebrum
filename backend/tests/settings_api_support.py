"""Helpers for the REST tests of the settings an admin or a vault's
maintainer changes in the app: accounts to change them as, and the accounts
database to look at afterwards."""

from __future__ import annotations

from fastapi.testclient import TestClient

from cerebrum.auth_db import AccountsStore
from tests.test_vault_routes import sign_up_member


def accounts_db(client: TestClient) -> AccountsStore:
    """The accounts database the app under test runs on."""
    db: AccountsStore = client.app.state.auth_db  # type: ignore[attr-defined]
    return db


def agent_headers(
    admin: TestClient, vault: str = "default", *, admin_flag: bool = False
) -> dict[str, str]:
    """An agent account with write on `vault`, made by `admin`: its token's
    header, with an admin flag on the account when `admin_flag`."""
    response = admin.post(
        "/api/accounts/agents",
        json={"username": "bot", "token_name": "bot", "vault": vault},
    )
    assert response.status_code == 201, response.text
    if admin_flag:
        db = accounts_db(admin)
        with db.writing() as conn:
            conn.execute(
                "UPDATE users SET is_admin = true WHERE id = %s",
                (response.json()["account"]["id"],),
            )
    return {"Authorization": f"Bearer {response.json()['token']}"}


def person_with_role(
    admin: TestClient, username: str, vault: str, role: str
) -> tuple[int, dict[str, str]]:
    """A non-admin account with `role` on `vault`, signed in: its id and its
    session's header."""
    session = sign_up_member(admin, username)
    accounts = admin.get("/api/accounts").json()
    user_id = int(next(a["id"] for a in accounts if a["username"] == username))
    response = admin.put(f"/api/vaults/{vault}/rules/{user_id}", json={"role": role})
    assert response.status_code == 200, response.text
    return user_id, session
