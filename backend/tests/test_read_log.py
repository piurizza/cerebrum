"""Who read which note, where a vault logs it."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum import read_log
from cerebrum.activity import prune_to_current_retention
from cerebrum.auth import Caller
from tests.accounts_sql import run
from tests.mcp_test_support import call_tool_over_http
from tests.postgres_support import connect_accounts
from tests.test_vault_owner_access import (
    _agent,
    _api_token,
    _db,
    _person,
    _rule,
    admin,
    extra_vaults,
)

__all__ = ["admin", "extra_vaults"]


def _reads(admin: TestClient) -> list[dict[str, Any]]:
    return list(admin.get("/api/activity?action=read").json()["entries"])


def _switch(admin: TestClient, logs: bool, vault: str = "hr", **headers: str) -> int:
    path = f"/api/vaults/{vault}/read-log"
    return admin.put(path, json={"logs_reads": logs}, headers=headers).status_code


def _told(admin: TestClient, headers: dict[str, str]) -> dict[str, bool]:
    listed = admin.get("/api/vaults", headers=headers).json()
    return {vault["name"]: vault["logs_reads"] for vault in listed}


def test_a_read_is_logged_only_where_switched_on(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    for vault in ("hr", "sales"):
        admin.put(f"/api/v/{vault}/notes/pay.md", json={"content": "x"})
        _rule(admin, bob.id, vault, "read")
    admin.get("/api/v/hr/notes/pay.md", headers=bob.session)
    assert not _reads(admin)

    assert _switch(admin, True) == 204
    assert _told(admin, bob.session)["hr"] is True
    assert _told(admin, bob.session)["sales"] is False
    for vault in ("hr", "hr", "sales"):
        found = admin.get(f"/api/v/{vault}/notes/pay.md", headers=bob.session)
        assert found.status_code == 200
    assert admin.get("/api/v/hr/notes/no.md", headers=bob.session).status_code == 404
    admin.get("/api/v/hr/search?q=pay", headers=bob.session)
    (entry,) = _reads(admin)
    assert (entry["username"], entry["vault"], entry["path"], entry["channel"]) == (
        "bob",
        "hr",
        "pay.md",
        "web",
    )
    # Not among the changes, unless asked for.
    everything = admin.get("/api/activity").json()["entries"]
    assert "read" not in {one["action"] for one in everything}
    assert [one["detail"] for one in everything if one["action"] == "read-log-set"] == [
        {"logs_reads": True}
    ]
    # Another token is another reader.
    _, token = _api_token(admin, bob)
    admin.get("/api/v/hr/notes/pay.md", headers=token)
    assert [one["channel"] for one in _reads(admin)] == ["api", "web"]

    assert _switch(admin, False) == 204
    run(_db(admin), "DELETE FROM lately_read")
    admin.get("/api/v/hr/notes/pay.md", headers=bob.session)
    assert len(_reads(admin)) == 2


def test_only_an_admin_switches_it(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "owner")
    assert _switch(admin, True, **bob.session) == 403
    assert _switch(admin, True, "nowhere") == 404
    assert _told(admin, bob.session)["hr"] is False


def test_files_older_versions_and_assistants(admin: TestClient) -> None:
    _, headers = _agent(admin, "bot", "hr")
    _switch(admin, True)
    admin.put("/api/v/hr/notes/a.md", json={"content": "x"})
    for content, kind in ((b"%PDF-1", "application/pdf"), (b"GIF89a", "image/gif")):
        made = admin.post(
            "/api/v/hr/attachments?note_path=a.md",
            content=content,
            headers={"Content-Type": kind},
        )
        shown = admin.get(f"/api/v/hr/attachments/{made.json()['path']}")
        assert shown.status_code == 200
    (entry,) = _reads(admin)
    assert entry["path"].endswith(".pdf")

    token = headers["Authorization"].removeprefix("Bearer ")
    call_tool_over_http(admin, token, "get-note", {"path": "a.md", "vault": "hr"})
    latest = _reads(admin)[0]
    assert (latest["username"], latest["channel"], latest["path"]) == (
        "bot",
        "mcp",
        "a.md",
    )


def test_every_way_to_a_note_s_text_is_logged_once(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "write")
    for name in ("a", "b"):
        admin.put(f"/api/v/hr/notes/{name}.md", content=name)
    _switch(admin, True)
    # The app's offline copy is one entry, and hides no read of a note.
    for name in ("a", "b"):
        copied = admin.get(
            f"/api/v/hr/notes/{name}.md",
            headers={**bob.session, "X-Offline-Copy": "true"},
        )
        assert copied.status_code == 200
    (entry,) = _reads(admin)
    assert (entry["path"], entry["detail"]) == (None, {"offline_copy": True})
    # A move answers with the text, also one that changes nothing.
    moved = admin.post(
        "/api/v/hr/notes/a.md/move", json={"new_path": "a.md"}, headers=bob.session
    )
    assert moved.status_code == 200
    # Another spelling is the same note.
    _, headers = _api_token(admin, bob)
    token = headers["Authorization"].removeprefix("Bearer ")
    for path in ("b.md", "x/../b.md", "./b.md"):
        call_tool_over_http(admin, token, "get-note", {"path": path, "vault": "hr"})
    assert [one["path"] for one in _reads(admin)] == ["b.md", "a.md", None]


def test_an_assistant_reading_a_proposal_is_logged(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "propose")
    _switch(admin, True)
    made = admin.put("/api/v/hr/notes/new.md", content="x", headers=bob.session)
    assert made.status_code == 202, made.text
    _, headers = _agent(admin, "bot", "hr")
    token = headers["Authorization"].removeprefix("Bearer ")
    number = made.json()["id"]
    call_tool_over_http(admin, token, "list-proposals", {"id": number, "vault": "hr"})
    (entry,) = _reads(admin)
    assert (entry["path"], entry["detail"]) == ("new.md", {"proposal": number})


def test_a_failed_entry_hides_no_later_read(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin.put("/api/v/hr/notes/a.md", content="x")
    _switch(admin, True)

    def fail(*_: object) -> None:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(read_log, "add_activity_entry", fail)
        assert admin.get("/api/v/hr/notes/a.md").status_code == 200
    assert not _reads(admin)
    admin.get("/api/v/hr/notes/a.md")
    assert len(_reads(admin)) == 1


def test_reads_are_kept_90_days_at_most(admin: TestClient) -> None:
    db = _db(admin)
    old = (datetime.now(UTC) - timedelta(days=91)).isoformat()
    with db.writing() as conn:
        for action in ("read", "edit"):
            conn.execute(
                "INSERT INTO activity (at, user_id, channel, action)"
                " VALUES (%s, 1, 'web', %s)",
                (old, action),
            )
    assert prune_to_current_retention(db) == 1
    left = run(db, "SELECT action FROM activity WHERE at = %s", (old,)).fetchall()
    assert [row["action"] for row in left] == ["edit"]


def test_a_write_that_gives_the_note_back_is_a_read_too(admin: TestClient) -> None:
    bob = _person(admin, "bob")
    _rule(admin, bob.id, "hr", "write")
    for path in ("a.md", "daily/2027-01-01.md", "b.md"):
        text = "- [ ] call\nsecret" if path == "a.md" else "secret"
        saved = admin.put(f"/api/v/hr/notes/{path}", content=text)
    (task,) = admin.get("/api/v/hr/tasks").json()
    assert _switch(admin, True) == 204
    answers = [
        # Ticks nothing, so it is no change.
        admin.post(
            "/api/v/hr/tasks/done",
            json={"path": "a.md", "line": task["line"], "text": "call", "done": False},
            headers=bob.session,
        ),
        admin.patch(
            "/api/v/hr/notes/b.md/properties",
            json={"set": {"status": "open"}, "base_version": saved.json()["version"]},
            headers=bob.session,
        ),
        admin.post(
            "/api/v/hr/tasks",
            json={"text": "x", "date": "2027-01-01"},
            headers=bob.session,
        ),
    ]
    assert ["secret" in answer.text or answer.text for answer in answers] == [True] * 3
    assert [one["path"] for one in _reads(admin)] == [
        "daily/2027-01-01.md",
        "b.md",
        "a.md",
    ]


def test_several_servers_log_a_read_once(admin: TestClient) -> None:
    _switch(admin, True)
    admin.put("/api/v/hr/notes/a.md", json={"content": "x"})
    run(_db(admin), "DELETE FROM lately_read")
    before = len(_reads(admin))
    servers = [_db(admin), connect_accounts()]
    app = admin.app
    assert isinstance(app, FastAPI)
    vault = app.state.vaults["hr"]

    def read(number: int) -> None:
        caller = Caller("1")
        read_log.record_read(servers[number % 2], caller, "web", vault, "a.md")

    with ThreadPoolExecutor(8) as threads:
        list(threads.map(read, range(24)))
    assert len(_reads(admin)) == before + 1


def test_a_clock_put_back_does_not_stop_the_log(admin: TestClient) -> None:
    admin.put("/api/v/hr/notes/a.md", json={"content": "x"})
    _switch(admin, True)
    admin.get("/api/v/hr/notes/a.md")
    run(_db(admin), "UPDATE lately_read SET at = at + interval '1 hour'")
    for _ in range(2):
        admin.get("/api/v/hr/notes/a.md")
    assert len(_reads(admin)) == 2
