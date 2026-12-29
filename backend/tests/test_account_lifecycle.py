"""Reset links, reactivating an account and erasing one."""

from __future__ import annotations

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts import service
from cerebrum.accounts.admin import list_accounts
from cerebrum.accounts.service import NO_PASSWORD_HASH
from cerebrum.auth_db import AccountsStore
from tests.accounts_sql import dump, run
from tests.test_vault_owner_access import (
    Person,
    _activity,
    _agent,
    _api_token,
    _person,
    _promote,
    _rule,
    admin,
    extra_vaults,
)
from tests.test_vault_routes import _PASSWORD

__all__ = ["admin", "extra_vaults"]

_NEW = "another-long-password"


def _db(admin: TestClient) -> AccountsStore:
    return cast(AccountsStore, admin.app.state.auth_db)  # type: ignore[attr-defined]


def _link(admin: TestClient, person: Person) -> str:
    made = admin.post(f"/api/accounts/{person.id}/password-reset")
    assert made.status_code == 201, made.text
    return str(made.json()["token"])


def _use(admin: TestClient, token: str, password: str = _NEW) -> int:
    body = {"token": token, "password": password}
    # Without the admin's own session.
    answer = admin.post(
        "/api/auth/reset-password", json=body, headers={"Authorization": ""}
    )
    if answer.status_code == 200:
        assert answer.json() == {"username": "bob"}
    return answer.status_code


def _signs_in(admin: TestClient, password: str) -> bool:
    body = {"username": "bob", "password": password}
    return admin.post("/api/auth/login", json=body).status_code == 200


def _live_sessions(admin: TestClient, person: Person) -> int:
    row = run(
        _db(admin),
        "SELECT count(*) FROM refresh_tokens WHERE user_id = %s AND revoked_at IS NULL",
        (person.id,),
    )
    return int(row.fetchone()[0])


def test_a_link_sets_a_new_password_once(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _, token = _api_token(admin, bob)
    assert _live_sessions(admin, bob) == 1
    link = _link(admin, bob)

    assert _use(admin, link, "short") == 400
    assert _use(admin, link) == 200
    assert _signs_in(admin, _NEW)
    assert _use(admin, link) == 400
    # The sign-in above, not the one from before.
    assert _live_sessions(admin, bob) == 1
    assert admin.get("/api/notes", headers=token).status_code == 200
    actions = ("password-reset-created", "password-reset")
    assert [len(_activity(admin, action)) for action in actions] == [1, 1]


def test_a_newer_link_or_a_day_ends_a_link(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    first, second = _link(admin, bob), _link(admin, bob)
    assert _use(admin, first) == 400
    with _db(admin).writing() as db:
        db.execute("UPDATE password_resets SET expires_at = '2020-01-01T00:00:00'")
    assert _use(admin, second) == 400


def test_an_api_token_makes_no_link(admin: TestClient) -> None:
    bob, carol = _person(admin, "bob"), _person(admin, "carol")
    _promote(admin, carol.id)
    _, token = _api_token(admin, carol)
    refused = admin.post(f"/api/accounts/{bob.id}/password-reset", headers=token)
    assert refused.status_code == 403
    assert "API token" in refused.json()["detail"]


def test_a_new_password_needs_no_wait(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    for _ in range(6):
        _signs_in(admin, "wrong")
    body = {"username": "bob", "password": "wrong"}
    assert admin.post("/api/auth/login", json=body).status_code == 429
    assert _use(admin, _link(admin, bob)) == 200
    assert _signs_in(admin, _NEW)


def test_a_sign_in_does_not_outlive_a_reset(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = _person(admin, "bob")
    checked = service._verify_password_or_dummy  # pylint: disable=protected-access

    def reset_meanwhile(password_hash: str, password: str) -> bool:
        is_right = checked(password_hash, password)
        with _db(admin).writing() as db:
            db.execute(
                "UPDATE users SET password_hash = 'another' WHERE id = %s", (bob.id,)
            )
        return is_right

    monkeypatch.setattr(service, "_verify_password_or_dummy", reset_meanwhile)
    assert not _signs_in(admin, _PASSWORD)


def test_nor_one_that_is_nearly_done(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The last step before the session starts, which can wait for the reset.
    link = _link(admin, _person(admin, "bob"))
    end_sign_in = service.end_sign_in

    def reset_meanwhile(*account: Any) -> None:
        with monkeypatch.context() as patched:
            patched.setattr(service, "end_sign_in", end_sign_in)
            assert _use(admin, link) == 200
        end_sign_in(*account)

    monkeypatch.setattr(service, "end_sign_in", reset_meanwhile)
    assert not _signs_in(admin, _PASSWORD)
    monkeypatch.undo()
    assert _signs_in(admin, _NEW)


def test_who_gets_no_link(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    agent_id, _ = _agent(admin, "bot", "hr")
    me = next(a for a in admin.get("/api/accounts").json() if a["is_admin"])
    for account in (me["id"], agent_id):
        refused = admin.post(f"/api/accounts/{account}/password-reset")
        assert refused.status_code == 403
    assert admin.post("/api/accounts/999/password-reset").status_code == 404
    path = f"/api/accounts/{bob.id}/password-reset"
    assert admin.post(path, headers=bob.session).status_code == 403
    link = _link(admin, bob)
    admin.post(f"/api/accounts/{bob.id}/deactivate")
    assert _use(admin, link) == 400
    assert admin.post(path).status_code == 403
    admin.post(f"/api/accounts/{bob.id}/reactivate")
    assert _use(admin, link) == 400


def test_a_reactivated_account_has_its_rules_and_no_old_credential(
    admin: TestClient,
) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "write")
    _, token = _api_token(admin, bob)
    admin.post(f"/api/accounts/{bob.id}/deactivate")
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 401
    assert admin.post(f"/api/accounts/{bob.id}/reactivate").status_code == 204
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 401
    assert _live_sessions(admin, bob) == 0

    # One that was being made while the account was deactivated.
    admin.post(f"/api/accounts/{bob.id}/deactivate")
    with _db(admin).writing() as conn:
        conn.execute("UPDATE api_tokens SET revoked_at = NULL")
    admin.post(f"/api/accounts/{bob.id}/reactivate")
    assert admin.get("/api/v/hr/notes", headers=token).status_code == 401

    assert _use(admin, _link(admin, bob)) == 200
    assert _signs_in(admin, _NEW)
    again = admin.get("/api/v/hr/notes", headers=bob.session)
    assert again.status_code == 200
    assert admin.post("/api/accounts/999/reactivate").status_code == 404


def test_erasing_leaves_a_number(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _promote(admin, bob.id)
    _api_token(admin, bob)
    db = _db(admin)
    with db.writing() as conn:
        conn.execute("UPDATE users SET is_admin = false WHERE id = %s", (bob.id,))
    _rule(admin, bob.id, "hr", "propose")
    for name in ("a", "b", "c"):
        made = admin.put(f"/api/v/hr/notes/{name}.md", content="x", headers=bob.session)
        assert made.is_success, made.text
        number = made.json()["id"]
        body = {"revision": made.json()["revision"], "version": None}
        if name == "a":
            decided = admin.post(f"/api/v/hr/proposals/{number}/accept", json=body)
            assert decided.is_success, decided.text
        if name == "b":
            body = {"revision": body["revision"], "reason": "no"}
            decided = admin.post(f"/api/v/hr/proposals/{number}/reject", json=body)
            assert decided.is_success, decided.text
    with db.writing() as conn:
        # As a damaged entry would be.
        conn.execute(
            "INSERT INTO activity (at, user_id, channel, action, detail)"
            " VALUES ('2026-01-01', 1, 'web', 'edit', '[1]')"
        )

    path = f"/api/accounts/{bob.id}/erase"
    assert admin.post(path).status_code == 403
    admin.post(f"/api/accounts/{bob.id}/deactivate")
    assert admin.post(path, headers=bob.session).status_code == 401
    for _ in range(2):
        assert admin.post(path).status_code == 204

    (account,) = [a for a in list_accounts(db) if a.id == bob.id]
    assert (account.username, account.is_erased) == (f"erased-{bob.id}", True)
    # Nothing in the accounts database names them any more.
    everything = dump(db)
    assert "'bob'" not in everything
    assert '"bob"' not in everything
    row = run(db, "SELECT * FROM users WHERE id = %s", (bob.id,)).fetchone()
    assert row["password_hash"] == NO_PASSWORD_HASH
    assert run(db, "SELECT count(*) FROM vault_rules").fetchone()[0] == 0
    # What it did is still there.
    assert _activity(admin, "account-erased")
    assert admin.get("/api/activity").status_code == 200
    assert admin.post(f"/api/accounts/{bob.id}/reactivate").status_code == 403
    # The name is free.
    _person(admin, "bob")


@pytest.mark.parametrize("taken", ["erased-2", "somebody"])
def test_an_erased_agent_keeps_its_entries_without_names(
    admin: TestClient, taken: str
) -> None:
    _person(admin, taken)
    agent_id, _ = _agent(admin, "bot-of-carol", "hr")
    if taken != "somebody":
        with _db(admin).writing() as db:
            db.execute(
                "UPDATE users SET username = %s WHERE username = %s",
                (f"erased-{agent_id}", taken),
            )
    admin.post(f"/api/accounts/{agent_id}/deactivate")
    assert admin.post(f"/api/accounts/{agent_id}/erase").status_code == 204
    (entry,) = _activity(admin, "agent-created")
    detail = entry["detail"]
    assert detail["account_id"] == agent_id
    assert "bot-of-carol" not in dump(_db(admin))
