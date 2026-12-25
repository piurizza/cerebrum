"""A vault's owner sets who may use it without being a server admin: its
rules, its default access and (as a maintainer may) its review period, from
a signed-in session or from a person's API token and never from an agent's
(R25, R26, R28, R30, KTD17, KTD18, KTD20; AE9, AE10)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.auth_db import auth_write_lock
from tests.mcp_test_support import issue_test_access_token
from tests.test_vault_routes import sign_up_member
from tests.vault_rows import set_default

_MAIN = "default"
# What a policy reports besides its two stored fields, when nothing locks it.
_UNLOCKED = {"locked": False, "env_var": None, "shadowed": None}


@dataclass(frozen=True)
class Person:
    """A non-admin account: its id, and a bearer header for its session."""

    id: int
    username: str
    session: dict[str, str]


@pytest.fixture
def extra_vaults(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """Extra vaults `hr` and `sales` beside the main one, and `archive`,
    served read-only, with the activity log on. Request it before `client`
    so the app is built with them."""
    del vault
    configured: list[dict[str, object]] = []
    for name in ("hr", "sales", "archive"):
        folder = tmp_path / name
        folder.mkdir()
        entry: dict[str, object] = {"name": name, "path": str(folder)}
        if name == "archive":
            entry |= {"read_only": True, "index_path": str(tmp_path / "archive.db")}
        configured.append(entry)
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(configured))
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")
    return ["hr", "sales", "archive"]


@pytest.fixture
def admin(extra_vaults: list[str], client: TestClient) -> TestClient:
    """`client` signed in as the first account, which is an admin."""
    del extra_vaults
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _db(admin: TestClient) -> sqlite3.Connection:
    db: sqlite3.Connection = admin.app.state.auth_db
    return db


def _person(admin: TestClient, username: str) -> Person:
    """A non-admin account made by an admin's invite, signed in."""
    session = sign_up_member(admin, username)
    accounts = admin.get("/api/accounts").json()
    account_id = next(a["id"] for a in accounts if a["username"] == username)
    return Person(id=int(account_id), username=username, session=session)


def _api_token(
    admin: TestClient, person: Person, *, read_only: bool = False
) -> tuple[int, dict[str, str]]:
    """A personal API token of `person`: its id and a bearer header."""
    response = admin.post(
        "/api/tokens",
        json={"name": "script", "read_only": read_only},
        headers=person.session,
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"]), {
        "Authorization": f"Bearer {response.json()['token']}"
    }


def _agent(admin: TestClient, username: str, vault: str) -> tuple[int, dict[str, str]]:
    """An agent account with write on `vault`: its id and its token's header."""
    response = admin.post(
        "/api/accounts/agents",
        json={"username": username, "token_name": "bot", "vault": vault},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["account"]["id"]), {
        "Authorization": f"Bearer {response.json()['token']}"
    }


def _rule(admin: TestClient, user_id: int, vault: str, role: str) -> None:
    """Give a rule the way an admin does, whatever the route under test."""
    response = admin.put(f"/api/vaults/{vault}/rules/{user_id}", json={"role": role})
    assert response.status_code == 200, response.text


def _roles(admin: TestClient, person: Person) -> dict[str, str]:
    response = admin.get("/api/vaults", headers=person.session)
    assert response.status_code == 200, response.text
    return {v["name"]: v["role"] for v in response.json()}


def _owner(admin: TestClient, username: str, vault: str = "hr") -> Person:
    person = _person(admin, username)
    _rule(admin, person.id, vault, "owner")
    return person


def _activity(admin: TestClient, action: str) -> list[sqlite3.Row]:
    return list(
        _db(admin)
        .execute(
            "SELECT user_id, token_id, channel, vault, detail FROM activity"
            " WHERE action = ? ORDER BY id",
            (action,),
        )
        .fetchall()
    )


# AE9: an owner who is not an admin shares their own vault, and only theirs.


def test_an_owner_gives_a_colleague_read_on_their_vault_only(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    assert _roles(admin, colleague) == {_MAIN: "write"}

    granted = admin.put(
        f"/api/vaults/hr/rules/{colleague.id}",
        json={"role": "read"},
        headers=owner.session,
    )

    assert granted.status_code == 200, granted.text
    assert granted.json() == {"user_id": colleague.id, "vault": "hr", "role": "read"}
    assert _roles(admin, colleague) == {_MAIN: "write", "hr": "read"}
    # Another vault she may read but does not own: refused, and nothing set.
    _rule(admin, owner.id, "sales", "read")
    refused = admin.put(
        f"/api/vaults/sales/rules/{colleague.id}",
        json={"role": "read"},
        headers=owner.session,
    )
    assert refused.status_code == 403, refused.text
    assert "sales" not in _roles(admin, colleague)


def test_a_vault_the_account_may_not_use_is_not_found_not_forbidden(
    admin: TestClient,
) -> None:
    """Like every vault route: an account learns no names of vaults it can't
    use, and an unknown vault answers the same."""
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    for vault in ("sales", "nosuch"):
        response = admin.put(
            f"/api/vaults/{vault}/rules/{colleague.id}",
            json={"role": "read"},
            headers=owner.session,
        )
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "Vault not found"}


def test_an_owner_can_make_another_person_an_owner_who_can_then_manage_access(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    second = _person(admin, "omar")
    third = _person(admin, "tess")

    made = admin.put(
        f"/api/vaults/hr/rules/{second.id}",
        json={"role": "owner"},
        headers=owner.session,
    )
    assert made.status_code == 200, made.text
    assert _roles(admin, second)["hr"] == "owner"

    granted = admin.put(
        f"/api/vaults/hr/rules/{third.id}",
        json={"role": "maintainer"},
        headers=second.session,
    )
    assert granted.status_code == 200, granted.text
    assert _roles(admin, third)["hr"] == "maintainer"


def _promote(admin: TestClient, user_id: int) -> None:
    accounts = admin.app.state.auth_db  # type: ignore[attr-defined]
    with auth_write_lock, accounts:
        accounts.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (user_id,))


def test_an_owner_removes_a_rule(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    _rule(admin, colleague.id, "hr", "read")

    removed = admin.delete(
        f"/api/vaults/hr/rules/{colleague.id}", headers=owner.session
    )

    assert removed.status_code == 204
    assert "hr" not in _roles(admin, colleague)
    # Removing a rule that is not there is no error, as for an admin.
    again = admin.delete(f"/api/vaults/hr/rules/{colleague.id}", headers=owner.session)
    assert again.status_code == 204


def test_an_owner_lists_the_rules_of_their_vault_only(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    other = _person(admin, "otto")
    _rule(admin, colleague.id, "hr", "read")
    _rule(admin, other.id, "sales", "write")
    # A rule on an admin account does nothing, so it is not listed. One can
    # be there only from before the account became an admin.
    promoted = _person(admin, "paula")
    _rule(admin, promoted.id, "hr", "none")
    _promote(admin, promoted.id)

    listed = admin.get("/api/vaults/hr/rules", headers=owner.session)

    assert listed.status_code == 200, listed.text
    assert listed.json() == [
        {"user_id": owner.id, "vault": "hr", "role": "owner"},
        {"user_id": colleague.id, "vault": "hr", "role": "read"},
    ]


def test_a_rule_on_an_admin_is_refused_and_an_old_one_can_be_removed(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    promoted = _person(admin, "paula")
    _rule(admin, promoted.id, "hr", "read")
    _promote(admin, promoted.id)

    for url, headers in (
        (f"/api/vault-rules/{promoted.id}/hr", {}),
        (f"/api/vaults/hr/rules/{promoted.id}", owner.session),
    ):
        refused = admin.put(url, json={"role": "write"}, headers=headers)
        assert refused.status_code == 409, refused.text
        assert "admins use every vault" in refused.json()["detail"]

    rules = admin.get("/api/vault-rules").json()
    kept = {"user_id": promoted.id, "vault": "hr", "role": "read"}
    assert kept in rules  # the refusal changed nothing
    removed = admin.delete(f"/api/vault-rules/{promoted.id}/hr")
    assert removed.status_code == 204
    assert kept not in admin.get("/api/vault-rules").json()


def test_the_main_vault_is_addressed_by_its_name(admin: TestClient) -> None:
    owner = _owner(admin, "olga", _MAIN)
    colleague = _person(admin, "colin")

    _rule(admin, colleague.id, _MAIN, "none")
    listed = admin.get(f"/api/vaults/{_MAIN}/rules", headers=owner.session).json()

    assert {"user_id": colleague.id, "vault": _MAIN, "role": "none"} in listed
    rows = (
        _db(admin)
        .execute(
            "SELECT vaults.key FROM vault_rules"
            " JOIN vaults ON vaults.id = vault_rules.vault_id"
        )
        .fetchall()
    )
    assert {row["key"] for row in rows} == {"@main"}
    assert _roles(admin, colleague) == {}


# The last owner.


def test_the_last_owner_cannot_remove_or_lower_their_own_rule(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    url = f"/api/vaults/hr/rules/{owner.id}"

    lowered = admin.put(url, json={"role": "write"}, headers=owner.session)
    removed = admin.delete(url, headers=owner.session)

    assert lowered.status_code == 403, lowered.text
    assert removed.status_code == 403, removed.text
    assert lowered.json() == removed.json()
    assert "owner" in lowered.json()["detail"]
    assert _roles(admin, owner)["hr"] == "owner"


def test_an_owner_may_step_down_once_another_owner_stands(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    second = _owner(admin, "omar")

    lowered = admin.put(
        f"/api/vaults/hr/rules/{owner.id}",
        json={"role": "write"},
        headers=owner.session,
    )
    assert lowered.status_code == 200, lowered.text

    # Now omar is the last one.
    removed = admin.delete(f"/api/vaults/hr/rules/{second.id}", headers=second.session)
    assert removed.status_code == 403, removed.text


def test_a_deactivated_owner_is_not_a_standing_owner(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    gone = _owner(admin, "gone")
    admin.post(f"/api/accounts/{gone.id}/deactivate")

    removed = admin.delete(f"/api/vaults/hr/rules/{owner.id}", headers=owner.session)

    assert removed.status_code == 403, removed.text


def test_an_admin_can_remove_the_last_owner_rule(admin: TestClient) -> None:
    owner = _owner(admin, "olga")

    removed = admin.delete(f"/api/vaults/hr/rules/{owner.id}")

    assert removed.status_code == 204
    assert "hr" not in _roles(admin, owner)
    # The vault is now managed by admins only, and no owner can come back
    # without one.
    assert (
        admin.put(
            f"/api/vaults/hr/rules/{owner.id}", json={"role": "owner"}
        ).status_code
        == 200
    )


# R28 and AE10: agents never get more than write, and never change access.


@pytest.mark.parametrize("role", ["maintainer", "owner"])
def test_an_admin_cannot_make_an_agent_a_maintainer_or_owner(
    admin: TestClient, role: str
) -> None:
    agent_id, _ = _agent(admin, "bot", "hr")

    per_vault = admin.put(f"/api/vaults/hr/rules/{agent_id}", json={"role": role})
    old_route = admin.put(f"/api/vault-rules/{agent_id}/hr", json={"role": role})

    assert per_vault.status_code == 403, per_vault.text
    assert old_route.status_code == 403, old_route.text
    assert "write" in per_vault.json()["detail"]


def test_an_owner_cannot_make_an_agent_a_maintainer_or_owner(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    agent_id, _ = _agent(admin, "bot", "hr")

    refused = admin.put(
        f"/api/vaults/hr/rules/{agent_id}",
        json={"role": "owner"},
        headers=owner.session,
    )
    allowed = admin.put(
        f"/api/vaults/hr/rules/{agent_id}",
        json={"role": "write"},
        headers=owner.session,
    )

    assert refused.status_code == 403, refused.text
    assert allowed.status_code == 200, allowed.text


def _access_requests(vault: str, user_id: int) -> list[tuple[str, str, object]]:
    return [
        ("GET", f"/api/vaults/{vault}/rules", None),
        ("PUT", f"/api/vaults/{vault}/rules/{user_id}", {"role": "read"}),
        ("DELETE", f"/api/vaults/{vault}/rules/{user_id}", None),
        ("GET", f"/api/vaults/{vault}/policy", None),
        ("PUT", f"/api/vaults/{vault}/access-default", {"access_without_rule": "read"}),
        ("PUT", f"/api/vaults/{vault}/review-period", {"review_period_days": 7}),
        ("GET", "/api/account-directory", None),
    ]


@pytest.mark.parametrize("index", range(7))
@pytest.mark.parametrize("flag", ["write", "admin-flag"])
def test_an_agents_token_is_refused_on_every_access_route(
    admin: TestClient, index: int, flag: str
) -> None:
    """Even an agent with write on the vault, and even one carrying an admin
    flag (KTD20): access is changed by a person, and answered for by one."""
    agent_id, headers = _agent(admin, "bot", "hr")
    if flag == "admin-flag":
        with _db(admin):
            _db(admin).execute(
                "UPDATE users SET is_admin = 1 WHERE id = ?", (agent_id,)
            )
    target = _person(admin, "colin")
    method, path, body = _access_requests("hr", target.id)[index]

    response = admin.request(method, path, json=body, headers=headers)

    assert response.status_code == 403, response.text
    assert not _activity(admin, "access-rule-set")
    rows = (
        _db(admin)
        .execute(
            "SELECT user_id, role FROM vault_rules"
            " WHERE vault_id = (SELECT id FROM vaults WHERE key = 'hr')"
        )
        .fetchall()
    )
    assert [(row["user_id"], row["role"]) for row in rows] == [(agent_id, "write")]


# R30: a person's token works, and the log names it.


def test_an_access_change_with_a_persons_token_is_logged_with_the_token(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    token_id, headers = _api_token(admin, owner)
    colleague = _person(admin, "colin")

    granted = admin.put(
        f"/api/vaults/hr/rules/{colleague.id}", json={"role": "read"}, headers=headers
    )
    removed = admin.delete(f"/api/vaults/hr/rules/{colleague.id}", headers=headers)
    default = admin.put(
        "/api/vaults/hr/access-default",
        json={"access_without_rule": "read"},
        headers=headers,
    )
    via_session = admin.put(
        f"/api/vaults/hr/rules/{colleague.id}",
        json={"role": "write"},
        headers=owner.session,
    )

    for response in (granted, default, via_session):
        assert response.status_code == 200, response.text
    assert removed.status_code == 204
    # The rows from setting the owner up, made by the admin, come first.
    [first, second] = [
        row for row in _activity(admin, "access-rule-set") if row["user_id"] == owner.id
    ]
    assert (first["user_id"], first["token_id"], first["channel"]) == (
        owner.id,
        token_id,
        "api",
    )
    assert first["vault"] == "hr"
    assert json.loads(first["detail"]) == {"account_id": colleague.id, "role": "read"}
    # A browser session names no token.
    assert (second["user_id"], second["token_id"], second["channel"]) == (
        owner.id,
        None,
        "web",
    )
    [gone] = _activity(admin, "access-rule-removed")
    assert gone["token_id"] == token_id
    [changed] = _activity(admin, "vault-default-access-set")
    assert changed["token_id"] == token_id
    assert json.loads(changed["detail"]) == {"access_without_rule": "read"}


def test_a_read_only_token_is_refused_every_access_route(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    _, headers = _api_token(admin, owner, read_only=True)
    colleague = _person(admin, "colin")

    for method, path, body in _access_requests("hr", colleague.id):
        response = admin.request(method, path, json=body, headers=headers)
        assert response.status_code == 403, (method, path, response.text)
    assert "hr" not in _roles(admin, colleague)


# A member who owns nothing.


def test_a_member_who_owns_no_vault_cannot_manage_access_or_list_accounts(
    admin: TestClient,
) -> None:
    member = _person(admin, "mia")
    _rule(admin, member.id, "hr", "maintainer")
    target = _person(admin, "colin")

    for method, path, body in _access_requests(_MAIN, target.id):
        if path.endswith(("/policy", "/review-period")):
            continue
        response = admin.request(method, path, json=body, headers=member.session)
        assert response.status_code == 403, (method, path, response.text)
    # A maintainer is no owner of hr either.
    for method, path, body in _access_requests("hr", target.id):
        if path.endswith(("/policy", "/review-period")):
            continue
        response = admin.request(method, path, json=body, headers=member.session)
        assert response.status_code == 403, (method, path, response.text)
    assert admin.get("/api/vaults/hr/rules").json() == [
        {"user_id": member.id, "vault": "hr", "role": "maintainer"}
    ]


def test_the_directory_lists_usernames_for_owners_and_admins_only(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    colin = _person(admin, "colin")
    gone = _person(admin, "gone")
    admin.post(f"/api/accounts/{gone.id}/deactivate")
    agent_id, _ = _agent(admin, "bot", "sales")

    for headers in (owner.session, admin.headers):
        response = admin.get("/api/account-directory", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json() == [
            {"id": owner.id, "username": "olga"},
            {"id": colin.id, "username": "colin"},
            {"id": agent_id, "username": "bot"},
        ]
    refused = admin.get("/api/account-directory", headers=colin.session)
    assert refused.status_code == 403


# Maintainers and the review period.


def test_a_maintainer_sets_the_review_period_and_nothing_else(
    admin: TestClient,
) -> None:
    maintainer = _person(admin, "mara")
    _rule(admin, maintainer.id, "hr", "maintainer")
    colleague = _person(admin, "colin")

    period = admin.put(
        "/api/vaults/hr/review-period",
        json={"review_period_days": 30},
        headers=maintainer.session,
    )
    policy = admin.get("/api/vaults/hr/policy", headers=maintainer.session)
    rule = admin.put(
        f"/api/vaults/hr/rules/{colleague.id}",
        json={"role": "read"},
        headers=maintainer.session,
    )
    default = admin.put(
        "/api/vaults/hr/access-default",
        json={"access_without_rule": "read"},
        headers=maintainer.session,
    )

    assert period.status_code == 200, period.text
    assert period.json() == {
        "access_without_rule": None,
        "review_period_days": 30,
        **_UNLOCKED,
    }
    assert policy.json() == period.json()
    assert rule.status_code == 403
    assert default.status_code == 403
    [entry] = _activity(admin, "vault-review-period-set")
    assert entry["user_id"] == maintainer.id
    assert json.loads(entry["detail"]) == {"review_period_days": 30}


def test_a_writer_can_neither_read_the_policy_nor_set_the_review_period(
    admin: TestClient,
) -> None:
    writer = _person(admin, "wes")
    _rule(admin, writer.id, "hr", "write")

    period = admin.put(
        "/api/vaults/hr/review-period",
        json={"review_period_days": 30},
        headers=writer.session,
    )
    policy = admin.get("/api/vaults/hr/policy", headers=writer.session)

    assert period.status_code == 403, period.text
    assert policy.status_code == 403, policy.text
    assert not _activity(admin, "vault-review-period-set")


def test_an_owner_sets_and_clears_the_review_period(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    url = "/api/vaults/hr/review-period"

    set_ = admin.put(url, json={"review_period_days": 14}, headers=owner.session)
    cleared = admin.put(url, json={"review_period_days": None}, headers=owner.session)

    assert set_.json()["review_period_days"] == 14
    assert cleared.json()["review_period_days"] is None


@pytest.mark.parametrize("days", [0, -3, "soon"])
def test_a_review_period_under_a_day_is_refused(
    admin: TestClient, days: object
) -> None:
    response = admin.put(
        "/api/vaults/hr/review-period", json={"review_period_days": days}
    )

    assert response.status_code == 422, response.text


# The vault's default access.


def test_an_owner_sets_the_default_for_accounts_without_a_rule(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    assert "hr" not in _roles(admin, colleague)

    response = admin.put(
        "/api/vaults/hr/access-default",
        json={"access_without_rule": "read"},
        headers=owner.session,
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "access_without_rule": "read",
        "review_period_days": None,
        **_UNLOCKED,
    }
    assert _roles(admin, colleague)["hr"] == "read"
    assert (
        admin.get("/api/vaults/hr/policy", headers=owner.session).json()
        == response.json()
    )


def test_propose_can_not_be_given_and_what_is_stored_keeps_working(
    admin: TestClient,
) -> None:
    """Every change of a propose account is refused, so giving the level
    would only mislead."""
    owner = _owner(admin, "olga")
    colleague = _person(admin, "colin")
    _rule(admin, colleague.id, "hr", "read")

    for url, body, headers in (
        (f"/api/vault-rules/{colleague.id}/hr", {"role": "propose"}, {}),
        (
            f"/api/vaults/hr/rules/{colleague.id}",
            {"role": "propose"},
            owner.session,
        ),
        (
            "/api/vaults/hr/access-default",
            {"access_without_rule": "propose"},
            owner.session,
        ),
    ):
        refused = admin.put(url, json=body, headers=headers)
        assert refused.status_code == 422, refused.text
        assert "can't be given yet" in refused.json()["detail"]
    assert _roles(admin, colleague)["hr"] == "read"
    policy = admin.get("/api/vaults/hr/policy").json()
    assert policy["access_without_rule"] is None

    # A default stored before: the review period can still be changed.
    set_default(_db(admin), "hr", "propose")
    response = admin.put("/api/vaults/hr/review-period", json={"review_period_days": 9})
    assert response.status_code == 200, response.text
    assert response.json()["access_without_rule"] == "propose"


def test_the_default_and_the_review_period_are_set_independently(
    admin: TestClient,
) -> None:
    admin.put("/api/vaults/hr/review-period", json={"review_period_days": 9})
    response = admin.put(
        "/api/vaults/hr/access-default", json={"access_without_rule": "read"}
    )
    assert response.json() == {
        "access_without_rule": "read",
        "review_period_days": 9,
        **_UNLOCKED,
    }

    cleared = admin.put(
        "/api/vaults/hr/access-default", json={"access_without_rule": None}
    )

    assert cleared.json() == {
        "access_without_rule": None,
        "review_period_days": 9,
        **_UNLOCKED,
    }


@pytest.mark.parametrize("level", ["maintainer", "owner", "admin"])
def test_a_default_above_write_is_refused(admin: TestClient, level: str) -> None:
    response = admin.put(
        "/api/vaults/hr/access-default", json={"access_without_rule": level}
    )

    assert response.status_code == 422, response.text
    assert admin.get("/api/vaults/hr/policy").json()["access_without_rule"] is None


def test_none_as_a_default_shuts_out_accounts_without_a_rule(admin: TestClient) -> None:
    colleague = _person(admin, "colin")
    assert _roles(admin, colleague) == {_MAIN: "write"}

    admin.put(
        f"/api/vaults/{_MAIN}/access-default", json={"access_without_rule": "none"}
    )

    assert _roles(admin, colleague) == {}


# Admins keep their reach, now to every rung.


def test_admins_reach_every_vault_and_grant_every_rung_but_propose_to_a_person(
    admin: TestClient,
) -> None:
    person = _person(admin, "colin")

    for role in ("write", "maintainer", "owner"):
        via_admin_route = admin.put(
            f"/api/vault-rules/{person.id}/sales", json={"role": role}
        )
        assert via_admin_route.status_code == 200, via_admin_route.text
        assert via_admin_route.json()["role"] == role
        assert _roles(admin, person)["sales"] == role
        via_vault_route = admin.put(
            f"/api/vaults/hr/rules/{person.id}", json={"role": role}
        )
        assert via_vault_route.status_code == 200, via_vault_route.text
        assert _roles(admin, person)["hr"] == role
    assert admin.get(f"/api/vaults/{_MAIN}/policy").status_code == 200
    assert admin.get("/api/vaults/nosuch/policy").status_code == 404


def test_an_admin_route_still_refuses_a_non_admin_and_keeps_the_old_levels(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga")

    refused = admin.get("/api/vault-rules", headers=owner.session)
    unknown = admin.put("/api/vault-rules/1/hr", json={"role": "admin"})

    assert refused.status_code == 403
    assert refused.json() == {"detail": "Admin privileges required"}
    assert unknown.status_code == 422


def test_an_owner_of_a_read_only_vault_still_manages_its_access(
    admin: TestClient,
) -> None:
    """A vault served read-only caps what anyone does to its notes, not who
    may be given access to it."""
    owner = _owner(admin, "olga", "archive")
    colleague = _person(admin, "colin")
    assert _roles(admin, owner)["archive"] == "read"

    granted = admin.put(
        f"/api/vaults/archive/rules/{colleague.id}",
        json={"role": "read"},
        headers=owner.session,
    )

    assert granted.status_code == 200, granted.text
    assert _roles(admin, colleague)["archive"] == "read"


def _manages(admin: TestClient, headers: dict[str, str]) -> dict[str, str | None]:
    response = admin.get("/api/vaults", headers=headers)
    assert response.status_code == 200, response.text
    return {v["name"]: v["manages"] for v in response.json()}


def test_vault_info_says_which_vaults_the_caller_manages(admin: TestClient) -> None:
    """`manages` is the access-management level, apart from `role`: it stays
    when a read-only vault caps `role` at read."""
    owner = _owner(admin, "olga", "archive")
    _rule(admin, owner.id, "hr", "maintainer")
    _rule(admin, owner.id, "sales", "write")

    assert _roles(admin, owner)["archive"] == "read"
    assert _manages(admin, owner.session) == {
        _MAIN: None,
        "hr": "maintainer",
        "sales": None,
        "archive": "owner",
    }
    assert set(_manages(admin, {}).values()) == {"owner"}


def test_an_agent_and_a_read_only_token_manage_nothing(admin: TestClient) -> None:
    owner = _owner(admin, "olga")
    _, read_only = _api_token(admin, owner, read_only=True)
    _, full = _api_token(admin, owner)
    agent_id, agent = _agent(admin, "bot", "hr")
    # Past the agent cap on purpose: the rule is inserted directly.
    with _db(admin):
        _db(admin).execute(
            "UPDATE vault_rules SET role = 'owner' WHERE user_id = ?"
            " AND vault_id = (SELECT id FROM vaults WHERE key = 'hr')",
            (agent_id,),
        )

    assert _manages(admin, full)["hr"] == "owner"
    assert _manages(admin, read_only)["hr"] is None
    assert _manages(admin, agent) == {"hr": None}


def test_unauthenticated_requests_are_refused(admin: TestClient) -> None:
    for method, path, body in _access_requests("hr", 1):
        response = admin.request(
            method, path, json=body, headers={"Authorization": "Bearer nope"}
        )
        assert response.status_code == 401, (method, path)


# AE4: a variable that sets the main vault's default access locks it (R5, KTD6).


@pytest.fixture
def read_on_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CEREBRUM_MAIN_VAULT_ACCESS=read`. Request it before `admin`."""
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "read")


def _store_main_default(admin: TestClient, level: str) -> None:
    """A default an owner stored before the variable was set, straight into
    the table."""
    set_default(_db(admin), "@main", level)


@pytest.mark.usefixtures("read_on_the_server")
def test_the_variable_wins_over_a_stored_default_and_the_policy_says_so(
    admin: TestClient,
) -> None:
    _store_main_default(admin, "write")
    colleague = _person(admin, "colin")
    owner = _owner(admin, "olga", _MAIN)

    assert _roles(admin, colleague)[_MAIN] == "read"
    for headers in (owner.session, admin.headers):
        policy = admin.get(f"/api/vaults/{_MAIN}/policy", headers=headers).json()
        assert policy == {
            "access_without_rule": "read",
            "review_period_days": None,
            "locked": True,
            "env_var": "CEREBRUM_MAIN_VAULT_ACCESS",
            "shadowed": "write",
        }
    # The instance settings report what applies.
    assert admin.get("/api/instance-settings").json()["main_vault_access"] == "read"
    # Clearing the stored default falls back to the variable's value.
    assert (
        admin.get("/api/instance-settings").json()["main_vault_access_fallback"]
        == "read"
    )


@pytest.mark.usefixtures("read_on_the_server")
def test_a_value_for_the_locked_default_is_a_409_for_an_owner_and_an_admin(
    admin: TestClient,
) -> None:
    owner = _owner(admin, "olga", _MAIN)
    url = f"/api/vaults/{_MAIN}/access-default"

    by_owner = admin.put(
        url, json={"access_without_rule": "write"}, headers=owner.session
    )
    by_admin = admin.put(url, json={"access_without_rule": "none"})

    for response in (by_owner, by_admin):
        assert response.status_code == 409, response.text
        assert "CEREBRUM_MAIN_VAULT_ACCESS" in response.json()["detail"]
    assert not _activity(admin, "vault-default-access-set")


@pytest.mark.usefixtures("read_on_the_server")
def test_null_clears_the_stored_default_under_the_lock(admin: TestClient) -> None:
    _store_main_default(admin, "write")
    url = f"/api/vaults/{_MAIN}/access-default"

    response = admin.put(url, json={"access_without_rule": None})

    assert response.status_code == 200, response.text
    assert response.json()["shadowed"] is None
    assert response.json()["access_without_rule"] == "read"
    assert response.json()["locked"] is True


@pytest.mark.usefixtures("read_on_the_server")
def test_the_lock_is_for_the_main_vault_only(admin: TestClient) -> None:
    response = admin.put(
        "/api/vaults/hr/access-default", json={"access_without_rule": "read"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["locked"] is False


def test_a_blank_variable_leaves_the_stored_default_in_force(
    admin: TestClient,
) -> None:
    colleague = _person(admin, "colin")
    assert _roles(admin, colleague)[_MAIN] == "write"

    response = admin.put(
        f"/api/vaults/{_MAIN}/access-default", json={"access_without_rule": "read"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["locked"] is False
    assert _roles(admin, colleague)[_MAIN] == "read"
    assert admin.get("/api/instance-settings").json()["main_vault_access"] == "read"


def test_the_fallback_is_the_built_in_default_not_the_stored_one(
    admin: TestClient,
) -> None:
    admin.put(
        f"/api/vaults/{_MAIN}/access-default", json={"access_without_rule": "read"}
    )

    body = admin.get("/api/instance-settings").json()

    assert body["main_vault_access"] == "read"
    assert body["main_vault_access_fallback"] == "write"
