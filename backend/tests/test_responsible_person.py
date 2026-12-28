"""Every agent has a responsible person (R9): the admin who creates it by
default, handed to another active person, never cleared (AE8), and an agent
whose person is deactivated stops working until an admin names a new one
(R27, KTD8). An agent's access is capped at write (R28, AE10)."""

from __future__ import annotations

import httpx2
import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.admin import NewAgent, create_agent_account
from cerebrum.accounts.service import ForbiddenError
from cerebrum.accounts.tokens import TokenLimits
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.accounts.vault_rules import set_vault_rule_by
from cerebrum.auth_db import AccountsStore, one
from tests.accounts_sql import run
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    call_tool_over_http,
    issue_test_access_token,
)
from tests.test_vault_routes import sign_up_member
from tests.vault_rows import vault_id


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    """`client` signed in as the first account, which is an admin."""
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _auth_db(client: TestClient) -> AccountsStore:
    conn: AccountsStore = client.app.state.auth_db
    return conn


def _account_id(admin: TestClient, username: str) -> int:
    accounts = admin.get("/api/accounts").json()
    return int(next(a["id"] for a in accounts if a["username"] == username))


def _create_agent(admin: TestClient) -> tuple[int, str]:
    response = admin.post(
        "/api/accounts/agents",
        json={"username": "bot", "token_name": "bot-token", "vault": "default"},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["account"]["id"]), str(response.json()["token"])


def _responsible_of(admin: TestClient, user_id: int) -> int | None:
    row = run(
        _auth_db(admin),
        "SELECT responsible_user_id FROM users WHERE id = %s",
        (user_id,),
    ).fetchone()
    return None if row[0] is None else int(row[0])


def _hand_over(
    admin: TestClient,
    agent_id: int,
    body: object,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    return admin.put(
        f"/api/accounts/{agent_id}/responsible-person", json=body, headers=headers
    )


def _second_admin(admin: TestClient) -> tuple[int, dict[str, str]]:
    """A second admin, and the bearer header to act as them."""
    member = sign_up_member(admin)
    member_id = _account_id(admin, "member")
    with _auth_db(admin).writing() as conn:
        conn.execute("UPDATE users SET is_admin = true WHERE id = %s", (member_id,))
    return member_id, member


def test_a_new_agent_is_the_responsibility_of_the_admin_who_creates_it(
    admin: TestClient,
) -> None:
    agent_id, _token = _create_agent(admin)
    admin_id = _account_id(admin, "mcp-test-user")

    assert _responsible_of(admin, agent_id) == admin_id
    agent = next(a for a in admin.get("/api/accounts").json() if a["id"] == agent_id)
    assert agent["responsible_user_id"] == admin_id
    # People have none.
    person = next(a for a in admin.get("/api/accounts").json() if a["id"] == admin_id)
    assert person["responsible_user_id"] is None


def test_deactivating_the_responsible_admin_stops_the_agent_until_reassigned(
    admin: TestClient,
) -> None:
    """AE8, over REST and over MCP."""
    agent_id, token = _create_agent(admin)
    first_admin_id = _account_id(admin, "mcp-test-user")
    second_admin_id, second = _second_admin(admin)
    bearer = {"Authorization": f"Bearer {token}"}
    assert admin.get("/api/notes", headers=bearer).status_code == 200

    deactivated = admin.post(
        f"/api/accounts/{first_admin_id}/deactivate", headers=second
    )
    assert deactivated.status_code == 204, deactivated.text

    refused = admin.get("/api/notes", headers=bearer)
    assert refused.status_code == 401
    assert "responsible person" in refused.json()["detail"]
    over_mcp = admin.post(
        "/api/mcp",
        json=INITIALIZE_PAYLOAD,
        headers={**MCP_HEADERS, **bearer},
    )
    assert over_mcp.status_code == 401
    description = over_mcp.json()["error_description"]
    assert "responsible person" in description
    # An agent can't generate a personal token, so it isn't told to.
    assert "personal API token" not in description
    assert ".." not in description

    handed = _hand_over(
        admin, agent_id, {"responsible_user_id": second_admin_id}, second
    )
    assert handed.status_code == 200, handed.text
    assert admin.get("/api/notes", headers=bearer).status_code == 200
    listed = call_tool_over_http(admin, token, "list-tasks", {})
    assert not listed["isError"], listed
    assert _responsible_of(admin, agent_id) == second_admin_id


def test_an_ordinary_bad_token_still_gets_the_plain_message(
    admin: TestClient,
) -> None:
    response = admin.get(
        "/api/notes", headers={"Authorization": "Bearer ag_cbm_pat_nonsense"}
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Not authenticated"


def test_an_agent_with_no_responsible_person_at_all_is_refused(
    admin: TestClient,
) -> None:
    """Only reachable by a database edited outside the app, but the check
    must not read a missing person as a pass."""
    agent_id, token = _create_agent(admin)
    with _auth_db(admin).writing() as conn:
        conn.execute(
            "UPDATE users SET responsible_user_id = NULL WHERE id = %s", (agent_id,)
        )

    response = admin.get("/api/notes", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert "responsible person" in response.json()["detail"]


def test_a_person_with_a_token_of_their_own_is_not_held_to_the_check(
    admin: TestClient,
) -> None:
    member = sign_up_member(admin)
    created = admin.post("/api/tokens", json={"name": "mine"}, headers=member)
    assert created.status_code == 201, created.text
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}

    assert admin.get("/api/notes", headers=bearer).status_code == 200


def test_an_agent_can_be_handed_to_any_other_active_person(
    admin: TestClient,
) -> None:
    agent_id, _token = _create_agent(admin)
    member_id, _ = _second_admin(admin)

    response = _hand_over(admin, agent_id, {"responsible_user_id": member_id})

    assert response.status_code == 200, response.text
    assert response.json()["responsible_user_id"] == member_id
    assert _responsible_of(admin, agent_id) == member_id


def test_handing_over_to_a_person_who_is_not_an_admin_is_allowed(
    admin: TestClient,
) -> None:
    agent_id, _token = _create_agent(admin)
    sign_up_member(admin)
    member_id = _account_id(admin, "member")

    response = _hand_over(admin, agent_id, {"responsible_user_id": member_id})

    assert response.status_code == 200, response.text


@pytest.fixture
def log_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The activity log on. Request it before `admin`, so the app is built
    with it."""
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")


def test_handing_over_is_recorded_in_the_activity_log(
    log_on: None, admin: TestClient
) -> None:
    del log_on
    agent_id, _token = _create_agent(admin)
    sign_up_member(admin)
    member_id = _account_id(admin, "member")
    admin_id = _account_id(admin, "mcp-test-user")

    _hand_over(admin, agent_id, {"responsible_user_id": member_id})

    row = run(
        _auth_db(admin), "SELECT action, detail FROM activity ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row["action"] == "agent-responsible-changed"
    assert row["detail"] == {
        "account_id": agent_id,
        "from": admin_id,
        "to": member_id,
    }


def _refusal_cases() -> list[tuple[str, int, object]]:
    return [
        ("agent", 403, "target-agent"),
        ("inactive", 403, "target-inactive"),
        ("unknown-person", 404, {"responsible_user_id": 999}),
        ("clear-null", 422, {"responsible_user_id": None}),
        ("clear-empty", 422, {}),
        ("not-a-number", 422, {"responsible_user_id": "me"}),
    ]


@pytest.mark.parametrize(
    ("label", "status", "body"),
    _refusal_cases(),
    ids=[case[0] for case in _refusal_cases()],
)
def test_a_refused_handover_leaves_the_responsible_person_as_it_was(
    admin: TestClient, label: str, status: int, body: object
) -> None:
    agent_id, _token = _create_agent(admin)
    admin_id = _account_id(admin, "mcp-test-user")
    if body == "target-agent":
        other = admin.post(
            "/api/accounts/agents",
            json={"username": "other-bot", "token_name": "t", "vault": "default"},
        )
        body = {"responsible_user_id": other.json()["account"]["id"]}
    elif body == "target-inactive":
        sign_up_member(admin)
        member_id = _account_id(admin, "member")
        assert admin.post(f"/api/accounts/{member_id}/deactivate").status_code == 204
        body = {"responsible_user_id": member_id}

    response = _hand_over(admin, agent_id, body)

    assert response.status_code == status, (label, response.text)
    assert _responsible_of(admin, agent_id) == admin_id


def test_only_an_agent_can_be_handed_over_and_it_must_exist(
    admin: TestClient,
) -> None:
    admin_id = _account_id(admin, "mcp-test-user")

    person = _hand_over(admin, admin_id, {"responsible_user_id": admin_id})
    unknown = _hand_over(admin, 999, {"responsible_user_id": admin_id})

    assert person.status_code == 403, person.text
    assert unknown.status_code == 404, unknown.text
    assert _responsible_of(admin, admin_id) is None


def test_a_non_admin_cannot_hand_an_agent_over(admin: TestClient) -> None:
    agent_id, _token = _create_agent(admin)
    member = sign_up_member(admin)
    member_id = _account_id(admin, "member")

    response = admin.put(
        f"/api/accounts/{agent_id}/responsible-person",
        json={"responsible_user_id": member_id},
        headers=member,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Admin privileges required"


# R28 / AE10: an agent's access is capped at write.


def _new_agent_row(auth_db: AccountsStore) -> int:
    with auth_db.writing() as conn:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, created_at, kind)"
            " VALUES ('agent', '!no-password', '2026-01-01T00:00:00', 'agent')"
            " RETURNING id"
        )
        return int(one(cursor)["id"])


def _set_rule(auth_db: AccountsStore, user_id: int, role: str) -> None:
    """A rule on `hr` for `user_id`, as the account itself asks for it: the
    account is no admin and holds no other rule, so only R28 can refuse."""
    vault_id(auth_db, "hr")
    set_vault_rule_by(auth_db, user_id, user_id, "hr", role)  # type: ignore[arg-type]


@pytest.mark.parametrize("role", ["maintainer", "owner"])
def test_an_agent_is_refused_a_maintainer_or_owner_rule(
    auth_db: AccountsStore, role: str
) -> None:
    agent_id = _new_agent_row(auth_db)

    with pytest.raises(ForbiddenError, match="agent"):
        _set_rule(auth_db, agent_id, role)

    assert run(auth_db, "SELECT COUNT(*) FROM vault_rules").fetchone()[0] == 0


@pytest.mark.parametrize("role", ["none", "read", "write"])
def test_an_agent_may_hold_any_rule_up_to_write(
    auth_db: AccountsStore, role: str
) -> None:
    agent_id = _new_agent_row(auth_db)

    _set_rule(auth_db, agent_id, role)

    stored = run(auth_db, "SELECT role FROM vault_rules").fetchone()
    assert stored["role"] == role


@pytest.mark.parametrize("role", ["write", "maintainer", "owner"])
def test_a_person_may_hold_the_rungs_from_write_up(
    auth_db: AccountsStore, role: str
) -> None:
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('alice', 'hash', '2026-01-01T00:00:00')"
        )

    _set_rule(auth_db, 1, role)

    assert run(auth_db, "SELECT role FROM vault_rules").fetchone()["role"] == role


def test_an_account_that_signs_in_through_a_provider_is_a_person_not_an_agent(
    auth_db: AccountsStore,
) -> None:
    person_id = _new_agent_row(auth_db)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
            " VALUES ('https://idp.example', 's', %s, '2026-01-01T00:00:00')",
            (person_id,),
        )
        conn.execute("UPDATE users SET kind = 'person' WHERE id = %s", (person_id,))

    _set_rule(auth_db, person_id, "maintainer")

    assert run(auth_db, "SELECT role FROM vault_rules").fetchone()["role"] == (
        "maintainer"
    )


def test_creating_an_agent_as_a_maintainer_is_refused_and_creates_nothing(
    auth_db: AccountsStore,
) -> None:
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, created_at)"
            " VALUES ('root', 'hash', true, '2026-01-01T00:00:00')"
        )
    agent = NewAgent(
        username="bot",
        token_name="t",
        limits=TokenLimits(),
        vault_key=MAIN_VAULT_KEY,
        role="maintainer",
    )

    with pytest.raises(ForbiddenError):
        create_agent_account(1, agent, auth_db)

    counts = [
        run(auth_db, f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("users", "vault_rules", "api_tokens")
    ]
    assert counts == [1, 0, 0]


def test_the_rules_route_gives_an_agent_no_more_than_write(
    admin: TestClient,
) -> None:
    """The ladder's rungs above write are given to people only: an agent
    stops at write (R28)."""
    agent_id, _token = _create_agent(admin)

    for role, status in (("write", 200), ("maintainer", 403), ("owner", 403)):
        response = admin.put(
            f"/api/vault-rules/{agent_id}/default", json={"role": role}
        )
        assert response.status_code == status, (role, response.text)
