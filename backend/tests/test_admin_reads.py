"""`CEREBRUM_ADMINS_USE_EVERY_VAULT` off: an admin manages every vault and reads
one through a rule, or with emergency access."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.auth_db import AccountsStore
from cerebrum.settings import get_settings
from tests.test_vault_owner_access import (
    Person,
    _activity,
    _agent,
    _api_token,
    _db,
    _owner,
    _person,
    _promote,
    _rule,
    admin,
    extra_vaults,
)

__all__ = ["admin", "extra_vaults"]

_HR = "/api/vaults/hr"


@pytest.fixture(autouse=True)
def _by_rule(monkeypatch: pytest.MonkeyPatch, admin: TestClient) -> None:
    del admin
    monkeypatch.setenv("CEREBRUM_ADMINS_USE_EVERY_VAULT", "false")
    # Emergency access and rules are recorded all the same.
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "false")
    get_settings.cache_clear()


def _reads(admin: TestClient, headers: dict[str, str] | None = None) -> bool:
    return admin.get("/api/v/hr/notes", headers=headers).status_code == 200


def _admin_id(admin: TestClient) -> int:
    return next(
        int(a["id"]) for a in admin.get("/api/accounts").json() if a["is_admin"]
    )


def _second_admin(admin: TestClient) -> Person:
    second = _person(admin, "second")
    _promote(admin, second.id)
    return second


def test_an_admin_manages_a_vault_that_it_cannot_read(admin: TestClient) -> None:
    assert not _reads(admin)
    for path in ("notes", "search?q=a", "graph", "tasks", "trash", "proposals"):
        assert admin.get(f"/api/v/hr/{path}").status_code == 404
    assert (
        admin.get("/api/search-vaults", params={"q": "a", "vault": "hr"}).status_code
        == 404
    )
    names = [vault["name"] for vault in admin.get("/api/vaults").json()]
    assert names == ["default"]

    listed = {v["name"]: v for v in admin.get("/api/vaults?all=true").json()}
    assert (listed["hr"]["role"], listed["hr"]["manages"]) == ("none", "owner")
    assert admin.get(f"{_HR}/rules").status_code == 200
    assert admin.get(f"{_HR}/preferences").status_code == 200
    body = {"home_note": "start.md"}
    assert admin.put(f"{_HR}/preferences", json=body).status_code == 200


def test_only_an_admin_is_told_of_the_others(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    listed = admin.get("/api/vaults?all=true", headers=bob.session).json()
    assert [vault["name"] for vault in listed] == ["default"]
    assert admin.get(f"{_HR}/preferences", headers=bob.session).status_code == 404


def test_a_token_only_for_reading_is_not_told_either(admin: TestClient) -> None:
    me = Person(_admin_id(admin), "admin", {})
    _, token = _api_token(admin, me, read_only=True)
    listed = admin.get("/api/vaults?all=true", headers=token).json()
    assert [vault["name"] for vault in listed] == ["default"]


def test_an_admin_is_let_in_by_someone_else(admin: TestClient) -> None:
    me = _admin_id(admin)
    refused = admin.put(f"{_HR}/rules/{me}", json={"role": "read"})
    assert refused.status_code == 403
    assert "emergency access" in refused.json()["detail"]

    owner = _owner(admin, "ana")
    directory = admin.get("/api/account-directory", headers=owner.session).json()
    assert me in [entry["id"] for entry in directory]
    given = admin.put(
        f"{_HR}/rules/{me}", json={"role": "write"}, headers=owner.session
    )
    assert given.status_code == 200
    assert _reads(admin)
    rules = admin.get(f"{_HR}/rules", headers=owner.session).json()
    assert me in [rule["user_id"] for rule in rules]
    # Its rule can't be raised by itself, though it could write.
    raised = admin.put(f"{_HR}/rules/{me}", json={"role": "owner"})
    assert raised.status_code == 403


def test_what_an_admin_gives_is_in_the_log_even_when_it_is_off(
    admin: TestClient,
) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "read")
    assert len(_activity(admin, "access-rule-set")) == 1


def test_emergency_access_reads_for_a_while_and_is_seen(
    admin: TestClient, tmp_path: Path
) -> None:
    (tmp_path / "hr" / "a.md").write_text("secret")
    owner = _owner(admin, "ana")
    url = f"{_HR}/emergency-access"
    assert admin.post(url, json={"reason": " ", "hours": 1}).status_code == 422
    assert admin.post(url, json={"reason": "x", "hours": 25}).status_code == 422
    body = {"reason": "Ana is ill", "hours": 2}
    assert admin.post(url, json=body, headers=owner.session).status_code == 403

    (taken,) = admin.post(url, json=body).json()
    assert taken["reason"] == "Ana is ill"
    assert _reads(admin)
    assert admin.put("/api/v/hr/notes/a.md", content="x").status_code == 403
    assert admin.get(url, headers=owner.session).json() == [taken | {"is_mine": False}]
    (entry,) = _activity(admin, "emergency-access")
    assert json.loads(entry["detail"])["reason"] == "Ana is ill"
    assert entry["vault"] == "hr"

    _run_out(_db(admin))
    assert not _reads(admin)
    # Its owner still sees it for a while.
    (seen,) = admin.get(url, headers=owner.session).json()
    assert (seen["is_active"], seen["reason"]) == (False, "Ana is ill")
    _run_out(_db(admin), 31)
    assert admin.get(url, headers=owner.session).json() == []


def _run_out(db: AccountsStore, days: int = 1) -> None:
    with db.writing() as conn:
        conn.execute(
            "UPDATE emergency_access SET expires_at = ?",
            ((datetime.now(UTC) - timedelta(days=days)).isoformat(),),
        )


def test_an_owner_ends_it_and_it_ends_with_the_admin_flag(admin: TestClient) -> None:
    second = _second_admin(admin)
    url = f"{_HR}/emergency-access"
    body = {"reason": "x"}
    assert admin.post(url, json=body, headers=second.session).status_code == 200
    assert _reads(admin, second.session)
    with _db(admin).writing() as db:
        db.execute("UPDATE users SET is_admin = 0 WHERE id = ?", (second.id,))
    assert not _reads(admin, second.session)
    _promote(admin, second.id)

    owner = _owner(admin, "ana")
    for _ in range(2):
        ended = admin.delete(f"{url}/{second.id}", headers=owner.session)
        assert ended.status_code == 204
    assert not _reads(admin, second.session)
    assert len(_activity(admin, "emergency-access-ended")) == 1


def test_it_does_not_lower_what_a_rule_gives(admin: TestClient) -> None:
    second = _second_admin(admin)
    _rule(admin, second.id, "hr", "write")
    admin.post(f"{_HR}/emergency-access", json={"reason": "x"}, headers=second.session)
    saved = admin.put("/api/v/hr/notes/a.md", content="x", headers=second.session)
    assert saved.status_code == 200


def test_it_is_not_offered_where_admins_use_every_vault(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_ADMINS_USE_EVERY_VAULT", "true")
    get_settings.cache_clear()
    assert _reads(admin)
    taken = admin.post(f"{_HR}/emergency-access", json={"reason": "x"})
    assert taken.status_code == 409


def test_a_new_vault_belongs_to_the_admin_who_made_it(
    admin: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "more").mkdir()
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(tmp_path / "more"))
    get_settings.cache_clear()
    made = admin.post("/api/vaults", json={"name": "new"})
    assert made.status_code == 201, made.text
    assert made.json()["vault"]["role"] == "owner"
    second = _second_admin(admin)
    assert admin.get("/api/v/new/notes", headers=second.session).status_code == 404


def test_a_second_one_keeps_the_first_in_sight(admin: TestClient) -> None:
    owner = _owner(admin, "ana")
    url = f"{_HR}/emergency-access"
    for reason in ("one", "two"):
        admin.post(url, json={"reason": reason})
    admin.delete(f"{url}/{_admin_id(admin)}")
    seen = admin.get(url, headers=owner.session).json()
    assert [(one["reason"], one["is_active"]) for one in seen] == [
        ("two", False),
        ("one", False),
    ]


def test_an_admin_does_not_take_away_their_own_refusal(admin: TestClient) -> None:
    owner, me = _owner(admin, "ana"), _admin_id(admin)
    path = f"/api/vault-rules/{me}/default"
    second = _second_admin(admin)
    assert admin.get("/api/notes").status_code == 200
    refusal = admin.put(path, json={"role": "none"}, headers=second.session)
    assert refusal.status_code == 200
    assert admin.delete(path).status_code == 403
    assert admin.get("/api/notes").status_code == 404
    assert admin.delete(path, headers=second.session).status_code == 204
    del owner


def test_the_log_says_nothing_of_notes_the_admin_cannot_read(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")
    get_settings.cache_clear()
    owner = _owner(admin, "ana")
    admin.put("/api/v/hr/notes/layoffs.md", content="x", headers=owner.session)
    admin.post(
        "/api/v/hr/notes/layoffs.md/move",
        json={"new_path": "gone.md"},
        headers=owner.session,
    )
    admin.put("/api/notes/open.md", content="x")

    def paths(query: str = "") -> list[str | None]:
        page = admin.get(f"/api/activity?user_id={owner.id}{query}").json()
        return [entry["path"] for entry in page["entries"]]

    assert paths()[0] is None
    assert paths("&path=layoffs") == []
    export = admin.get("/api/activity.csv").text
    assert "open.md" in export
    assert "layoffs" not in export
    assert "gone.md" not in export

    monkeypatch.setenv("CEREBRUM_ADMINS_USE_EVERY_VAULT", "true")
    get_settings.cache_clear()
    assert paths()[0] is not None


def test_an_agents_token_is_limited_to_a_vault_the_admin_cannot_read(
    admin: TestClient,
) -> None:
    agent_id, _ = _agent(admin, "bot", "hr")
    body = {"name": "t", "vaults": ["hr"]}
    made = admin.post(f"/api/accounts/{agent_id}/tokens", json=body)
    assert made.status_code == 201, made.text
    assert admin.post("/api/tokens", json=body).status_code == 404


def test_an_admin_who_owns_counts_as_an_owner(admin: TestClient) -> None:
    owner, second = _owner(admin, "ana"), _second_admin(admin)
    path = f"{_HR}/rules/{owner.id}"
    body = {"role": "read"}
    assert admin.put(path, json=body, headers=owner.session).status_code == 403
    _rule(admin, second.id, "hr", "owner")
    assert admin.put(path, json=body, headers=owner.session).status_code == 200


def test_the_activity_log_keeps_a_vaults_tags_to_itself(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")
    get_settings.cache_clear()
    owner = _owner(admin, "ana")
    admin.put(
        "/api/v/hr/notes/a.md",
        content="---\ntags: [layoffs]\n---\n",
        headers=owner.session,
    )
    renamed = admin.post(
        "/api/v/hr/tags/rename",
        json={"tag": "layoffs", "new_tag": "changes"},
        headers=owner.session,
    )
    assert renamed.status_code == 200, renamed.text
    entries = admin.get("/api/activity?action=tag-rename").json()["entries"]
    assert [entry["detail"] for entry in entries] == [None]
