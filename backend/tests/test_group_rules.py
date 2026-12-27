"""Vault access through the identity provider's groups (`accounts/groups.py`):
what a group gives, how long it lasts, and what comes before it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.groups import MAX_GROUP_NAME
from cerebrum.accounts.oidc import VerifiedIdentity
from cerebrum.accounts.oidc_accounts import link_identity
from cerebrum.auth_db import AccountsStore
from tests.oidc_fake import ISSUER, FakeProvider, configure_oidc_env
from tests.test_oidc_routes import _link, _provider_sign_in, _run_flow
from tests.test_vault_owner_access import (
    Person,
    _activity,
    _agent,
    _api_token,
    _owner,
    _person,
    _promote,
    _roles,
    _rule,
    admin,
    extra_vaults,
)
from tests.vault_rows import set_default

__all__ = ["admin", "extra_vaults"]

_RULES = "/api/vaults/hr/group-rules"


@pytest.fixture(autouse=True)
def _provider(monkeypatch: pytest.MonkeyPatch, admin: TestClient) -> None:
    del admin
    configure_oidc_env(monkeypatch)


def _db(admin: TestClient) -> AccountsStore:
    db: AccountsStore = admin.app.state.auth_db  # type: ignore[attr-defined]
    return db


def _give(admin: TestClient, group: str, role: str, vault: str = "hr") -> None:
    response = admin.put(
        f"/api/vaults/{vault}/group-rules", json={"group": group, "role": role}
    )
    assert response.status_code == 200, response.text


def _linked(admin: TestClient, username: str) -> Person:
    person = _person(admin, username)
    _link(admin, person.id, username)
    return person


def _sign_in(
    admin: TestClient, provider: FakeProvider, username: str, *groups: str
) -> None:
    _provider_sign_in(admin, provider, username, list(groups))


def _hr(admin: TestClient, person: Person) -> str | None:
    return _roles(admin, person).get("hr")


def _run_out(admin: TestClient) -> None:
    with _db(admin).writing() as db:
        db.execute(
            "UPDATE group_members SET signed_in_at = '2020-01-01T00:00:00+00:00'"
        )


def test_a_group_gives_its_members_a_vault_until_they_leave_it(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "/teams/hr", "write")
    assert _hr(admin, bob) is None

    _sign_in(admin, fake_provider, "bob", "/teams/hr", "staff")
    assert _hr(admin, bob) == "write"
    assert "sales" not in _roles(admin, bob)
    assert admin.get(_RULES).json() == [
        {"group": "/teams/hr", "role": "write", "members": 1}
    ]

    _sign_in(admin, fake_provider, "bob", "staff")
    assert _hr(admin, bob) is None


def test_a_rule_made_after_the_sign_in_counts_at_once(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _sign_in(admin, fake_provider, "bob", "hr")
    _give(admin, "hr", "read")
    assert _hr(admin, bob) == "read"
    _give(admin, "hr", "propose")
    assert _hr(admin, bob) == "propose"

    assert admin.delete(_RULES, params={"group": "hr"}).status_code == 204
    assert admin.delete(_RULES, params={"group": "hr"}).status_code == 204
    assert _hr(admin, bob) is None


def test_what_a_group_gives_runs_out_for_a_token_too(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "write")
    _sign_in(admin, fake_provider, "bob", "hr")
    _, token = _api_token(admin, bob)
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 200
    ends = admin.get("/api/account/identity", headers=bob.session).json()
    assert ends["group_access_ends"].endswith("+00:00")

    _run_out(admin)
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 404
    ends = admin.get("/api/account/identity", headers=bob.session).json()
    assert ends["group_access_ends"] is None

    _sign_in(admin, fake_provider, "bob", "hr")
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 200


def test_the_highest_of_the_groups_and_the_default_counts(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "a", "read")
    _give(admin, "b", "write")
    _give(admin, "c", "propose")
    _sign_in(admin, fake_provider, "bob", "a", "b", "c")
    assert _hr(admin, bob) == "write"

    # A group never takes away, or a list that ran out would give it back.
    _sign_in(admin, fake_provider, "bob", "a")
    set_default(_db(admin), "hr", "propose")
    assert _hr(admin, bob) == "propose"


@pytest.mark.parametrize("rule", ["none", "read"])
def test_an_accounts_own_rule_comes_first(
    admin: TestClient, fake_provider: FakeProvider, rule: str
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "write")
    _rule(admin, bob.id, "hr", rule)
    _sign_in(admin, fake_provider, "bob", "hr")
    assert _hr(admin, bob) == (None if rule == "none" else rule)


def test_a_list_from_another_provider_or_an_unlinked_one_counts_for_nothing(
    admin: TestClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr")

    configure_oidc_env(monkeypatch, OIDC_ISSUER="https://other.example.com")
    assert _hr(admin, bob) is None
    configure_oidc_env(
        monkeypatch, OIDC_ISSUER="", OIDC_CLIENT_ID="", OIDC_CLIENT_SECRET=""
    )
    assert _hr(admin, bob) is None
    configure_oidc_env(monkeypatch)
    assert _hr(admin, bob) == "read"

    unlinked = admin.delete("/api/account/identity", headers=bob.session)
    assert unlinked.status_code == 204
    assert _hr(admin, bob) is None


def test_a_shorter_time_counts_for_who_signed_in_before(
    admin: TestClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr")
    two_days_ago = datetime.now(UTC) - timedelta(days=2)
    with _db(admin).writing() as db:
        db.execute(
            "UPDATE group_members SET signed_in_at = ?",
            (two_days_ago.isoformat(timespec="seconds"),),
        )
    assert _hr(admin, bob) == "read"
    configure_oidc_env(monkeypatch, OIDC_GROUP_ACCESS_DAYS="1")
    assert _hr(admin, bob) is None
    assert admin.get(_RULES).json()[0]["members"] == 0


def test_a_list_left_behind_by_an_older_version_counts_for_nothing(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr")
    # 0.8.0 unlinks without knowing of the list.
    with _db(admin).writing() as db:
        db.execute("DELETE FROM oidc_identities WHERE user_id = ?", (bob.id,))
    assert _hr(admin, bob) is None
    assert admin.get(_RULES).json()[0]["members"] == 0


def test_linking_the_same_identity_again_brings_the_groups_up_to_date(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr")
    with _db(admin).writing() as db:
        subject = db.execute(
            "SELECT subject FROM oidc_identities WHERE user_id = ?", (bob.id,)
        ).fetchone()["subject"]
    link_identity(
        _db(admin),
        VerifiedIdentity(
            issuer=ISSUER, subject=subject, display_name=None, groups=frozenset()
        ),
        bob.id,
    )
    assert _hr(admin, bob) is None


def test_no_end_is_told_for_a_vault_that_its_own_rule_decides(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr")
    url = "/api/account/identity"
    assert admin.get(url, headers=bob.session).json()["group_access_ends"]
    _rule(admin, bob.id, "hr", "none")
    assert admin.get(url, headers=bob.session).json()["group_access_ends"] is None


def test_an_invited_account_has_its_groups_from_the_start(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    _give(admin, "hr", "read")
    invite = admin.post("/api/invites").json()["token"]
    fake_provider.subject = "carol"
    fake_provider.extra_claims["groups"] = ["hr"]
    _run_flow(admin, fake_provider, "register", username="carol", invite_token=invite)
    assert admin.get(_RULES).json()[0]["members"] == 1


def test_an_agent_gets_nothing_from_a_group(admin: TestClient) -> None:
    agent_id, token = _agent(admin, "bot", "sales")
    _give(admin, "hr", "write")
    with _db(admin).writing() as db:
        db.execute(
            "INSERT INTO oidc_identities VALUES (?, 'bot', ?, NULL, '2026-01-01')",
            (ISSUER, agent_id),
        )
        db.execute(
            "INSERT INTO group_members VALUES (?, 'hr', ?, '2999-01-01')",
            (agent_id, ISSUER),
        )
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 404


def test_only_an_owner_sets_group_rules_and_each_is_logged(admin: TestClient) -> None:
    ana, bob = _owner(admin, "ana"), _person(admin, "bob")
    _rule(admin, bob.id, "hr", "maintainer")
    body = {"group": " hr ", "role": "read"}
    assert admin.put(_RULES, json=body, headers=ana.session).json() == [
        {"group": "hr", "role": "read", "members": 0}
    ]
    assert admin.put(_RULES, json=body, headers=bob.session).status_code == 403
    assert admin.get(_RULES, headers=bob.session).status_code == 403
    _, read_only = _api_token(admin, ana, read_only=True)
    assert admin.put(_RULES, json=body, headers=read_only).status_code == 403
    admin.delete(_RULES, params={"group": "hr"}, headers=ana.session)

    assert [
        json.loads(row["detail"]) for row in _activity(admin, "group-rule-set")
    ] == [{"group": "hr", "role": "read"}]
    assert len(_activity(admin, "group-rule-removed")) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"group": "hr", "role": "owner"},
        {"group": "hr", "role": "none"},
        {"group": "  ", "role": "read"},
        {"group": "x" * (MAX_GROUP_NAME + 1), "role": "read"},
    ],
)
def test_a_group_rule_it_cannot_hold_is_refused(
    admin: TestClient, body: dict[str, str]
) -> None:
    assert admin.put(_RULES, json=body).status_code == 422


def test_an_admin_is_told_of_no_end(
    admin: TestClient, fake_provider: FakeProvider
) -> None:
    bob = _linked(admin, "bob")
    _give(admin, "hr", "read")
    _sign_in(admin, fake_provider, "bob", "hr", "x" * (MAX_GROUP_NAME + 1))
    _promote(admin, bob.id)
    own = admin.get("/api/account/identity", headers=bob.session).json()
    assert own["group_access_ends"] is None
