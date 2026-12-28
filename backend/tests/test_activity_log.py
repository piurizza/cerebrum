"""The activity log (R9-R12): what is recorded, through which channel, that
secrets stay out of it, and the daily prune (AE4)."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cerebrum import activity
from cerebrum.activity import prune_activity
from cerebrum.api import activity as activity_api
from cerebrum.auth_db import AccountsStore, hash_token
from cerebrum.settings import Settings, get_settings
from cerebrum.settings_store import server_timezone
from tests.accounts_sql import run
from tests.mcp_test_support import (
    call_tool_over_http,
    issue_test_access_token,
)
from tests.postgres_support import connect_accounts
from tests.test_vault_routes import sign_up_member

_PNG = b"\x89PNG\r\n\x1a\n" + b"rest-of-file"


@pytest.fixture
def log_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The log on. Request it before `client` so the app is built with it."""
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")


@pytest.fixture
def admin(log_on: None, client: TestClient) -> TestClient:
    """`client` signed in as the first account (an admin), with a browser
    session's credential."""
    del log_on
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _rows(client: TestClient) -> list[sqlite3.Row]:
    auth_db: AccountsStore = client.app.state.auth_db  # type: ignore[attr-defined]
    return run(auth_db, "SELECT * FROM activity ORDER BY id").fetchall()


def _actions(client: TestClient) -> list[tuple[str, str | None]]:
    return [(row["action"], row["path"]) for row in _rows(client)]


def _api_token(admin: TestClient, *, read_only: bool = False) -> str:
    response = admin.post("/api/tokens", json={"name": "bot", "read_only": read_only})
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# What is recorded for note changes.


def test_with_the_log_off_a_note_write_adds_no_row(
    authenticated_client: TestClient,
) -> None:
    assert authenticated_client.put("/api/notes/a.md", content="x").status_code == 200

    assert _rows(authenticated_client) == []


def test_a_session_write_records_the_account_and_the_web_channel(
    admin: TestClient,
) -> None:
    assert admin.put("/api/notes/a.md", content="x").status_code == 200

    (row,) = _rows(admin)
    assert row["user_id"] == 1
    assert row["token_id"] is None
    assert row["channel"] == "web"
    assert (row["vault"], row["action"], row["path"]) == ("default", "create", "a.md")
    assert row["detail"] is None
    assert row["at"].utcoffset() == timedelta(0)


def test_a_put_records_create_for_a_new_path_and_edit_for_an_existing_one(
    admin: TestClient,
) -> None:
    admin.put("/api/notes/a.md", content="one")
    admin.put("/api/notes/a.md", content="two")

    assert _actions(admin) == [("create", "a.md"), ("edit", "a.md")]


def test_an_api_token_write_records_the_token_and_the_api_channel(
    admin: TestClient,
) -> None:
    token = _api_token(admin)

    response = admin.put("/api/notes/a.md", content="x", headers=_bearer(token))

    assert response.status_code == 200
    token_id = admin.get("/api/tokens").json()[0]["id"]
    row = _rows(admin)[-1]
    assert (row["channel"], row["token_id"], row["action"]) == (
        "api",
        token_id,
        "create",
    )


def test_a_move_records_one_row_with_the_old_path_in_detail(admin: TestClient) -> None:
    admin.put("/api/notes/a.md", content="x")
    admin.put("/api/notes/b.md", content="see [a](a.md)")
    before = len(_rows(admin))

    response = admin.post("/api/notes/a.md/move", json={"new_path": "c.md"})

    assert response.status_code == 200
    (row,) = _rows(admin)[before:]
    assert (row["action"], row["path"]) == ("move", "c.md")
    assert row["detail"] == {"from": "a.md"}


def test_a_delete_attachment_and_task_changes_are_recorded(
    admin: TestClient,
) -> None:
    admin.put("/api/notes/a.md", content="x")
    upload = admin.post(
        "/api/attachments",
        params={"note_path": "a.md"},
        content=_PNG,
        headers={"Content-Type": "image/png"},
    )
    added = admin.post(
        "/api/tasks", json={"text": "Buy", "date": "2026-10-26", "heading": "Week"}
    )
    task = added.json()["task"]
    admin.post(
        "/api/tasks/done",
        json={
            "path": task["path"],
            "line": task["line"],
            "text": task["text"],
            "done": True,
            "date": "2026-10-26",
        },
    )
    admin.delete("/api/notes/a.md")

    assert upload.status_code == 200 and added.status_code == 201
    assert [action for action, _ in _actions(admin)] == [
        "create",
        "attach",
        "task-add",
        "task-done",
        "delete",
    ]


@pytest.mark.parametrize(
    "refused", ["conflict", "read-only-token"], ids=["conflict", "read-only-token"]
)
def test_a_refused_write_records_nothing(admin: TestClient, refused: str) -> None:
    admin.put("/api/notes/a.md", content="x")
    admin.put("/api/notes/b.md", content="y")
    before = len(_rows(admin))
    if refused == "conflict":
        response = admin.post("/api/notes/a.md/move", json={"new_path": "b.md"})
        assert response.status_code == 409
    else:
        read_only = _api_token(admin, read_only=True)
        before = len(_rows(admin))
        response = admin.put("/api/notes/c.md", content="z", headers=_bearer(read_only))
        assert response.status_code == 403

    assert len(_rows(admin)) == before


def test_a_failed_insert_leaves_the_write_done_and_logs_a_warning(
    admin: TestClient, caplog: pytest.LogCaptureFixture, vault: Path
) -> None:
    auth_db: AccountsStore = admin.app.state.auth_db  # type: ignore[attr-defined]
    with auth_db.writing() as conn:
        conn.execute("DROP TABLE activity")

    with caplog.at_level(logging.WARNING, logger="cerebrum.activity"):
        response = admin.put("/api/notes/a.md", content="x")

    assert response.status_code == 200
    assert (vault / "a.md").is_file()
    assert "could not record create in the activity log" in caplog.text


# MCP (AE4).


def test_an_mcp_update_note_records_the_agent_its_token_and_the_mcp_channel(
    admin: TestClient,
) -> None:
    """AE4."""
    admin.put("/api/notes/a.md", content="x")
    token = _api_token(admin)
    token_id = admin.get("/api/tokens").json()[0]["id"]

    result = call_tool_over_http(
        admin,
        token,
        "update-note",
        {"path": "a.md", "content": "new", "base_version": "*"},
    )

    assert not result["isError"], result
    row = _rows(admin)[-1]
    assert (row["user_id"], row["token_id"], row["channel"]) == (1, token_id, "mcp")
    assert (row["vault"], row["action"], row["path"]) == ("default", "edit", "a.md")
    # The note's creation, the token's, and the update.
    assert [r["action"] for r in _rows(admin)] == ["create", "token-created", "edit"]


def test_every_mcp_write_tool_records_one_row(admin: TestClient) -> None:
    token = _api_token(admin)

    def call(tool: str, arguments: dict[str, object]) -> None:
        result = call_tool_over_http(admin, token, tool, arguments)
        assert not result["isError"], result

    call("create-note", {"path": "a.md", "content": "x"})
    call("append-to-note", {"path": "a.md", "content": "more"})
    call("edit-note", {"path": "a.md", "old_text": "more", "new_text": "less"})
    call("add-task", {"text": "Buy", "date": "2026-10-26"})
    call("move-note", {"path": "a.md", "new_path": "b.md"})
    call("delete-note", {"path": "b.md"})

    rows = _rows(admin)[1:]  # after the token's own row
    assert [row["action"] for row in rows] == [
        "create",
        "edit",
        "edit",
        "task-add",
        "move",
        "delete",
    ]
    assert {row["channel"] for row in rows} == {"mcp"}
    assert (rows[4]["path"], rows[4]["detail"]) == ("b.md", {"from": "a.md"})


def test_a_refused_mcp_write_records_nothing(admin: TestClient) -> None:
    token = _api_token(admin)
    before = len(_rows(admin))

    result = call_tool_over_http(
        admin,
        token,
        "update-note",
        {"path": "missing.md", "content": "x", "base_version": "*"},
    )

    assert result["isError"]
    assert len(_rows(admin)) == before


# Admin actions.


def test_admin_actions_each_record_one_row(admin: TestClient) -> None:
    sign_up_member(admin)
    member_id = next(
        a["id"] for a in admin.get("/api/accounts").json() if a["username"] == "member"
    )
    before = len(_rows(admin))

    assert admin.put(
        f"/api/vault-rules/{member_id}/default", json={"role": "read"}
    ).is_success
    agent = admin.post(
        "/api/accounts/agents",
        json={
            "username": "agent-alpha",
            "token_name": "alpha-token",
            "vault": "default",
        },
    )
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["account"]["id"]
    assert admin.post("/api/invites").status_code == 201
    token_id = agent.json()["id"]
    assert (
        admin.delete(f"/api/accounts/{agent_id}/tokens/{token_id}").status_code == 204
    )
    assert admin.post(f"/api/accounts/{member_id}/deactivate").status_code == 204

    rows = _rows(admin)[before:]
    assert [row["action"] for row in rows] == [
        "access-rule-set",
        "agent-created",
        "invite-created",
        "token-revoked",
        "account-deactivated",
    ]
    assert {row["user_id"] for row in rows} == {1}
    assert (rows[0]["vault"], rows[0]["detail"]) == (
        "default",
        {"account_id": member_id, "role": "read"},
    )
    assert rows[3]["detail"] == {
        "account_id": agent_id,
        "token_id": token_id,
    }


def test_token_and_invite_secrets_never_reach_the_log(admin: TestClient) -> None:
    secrets = []
    own = admin.post("/api/tokens", json={"name": "bot"})
    secrets.append(own.json()["token"])
    agent = admin.post(
        "/api/accounts/agents",
        json={"username": "agent-alpha", "token_name": "t", "vault": "default"},
    )
    secrets.append(agent.json()["token"])
    minted = admin.post(
        f"/api/accounts/{agent.json()['account']['id']}/tokens", json={"name": "t2"}
    )
    secrets.append(minted.json()["token"])
    secrets.append(admin.post("/api/invites").json()["token"])

    dump = repr(_rows(admin))

    assert len(_rows(admin)) == 4
    for secret in secrets:
        assert secret not in dump
        assert hash_token(secret) not in dump


# Retention.


def _insert_old_rows(auth_db: AccountsStore, ages_days: list[int]) -> None:
    now = datetime.now(UTC)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at)"
            " VALUES (1, 'alpha-lead', 'unused', %s) ON CONFLICT DO NOTHING",
            (now.isoformat(),),
        )
        conn.cursor().executemany(
            "INSERT INTO activity (at, user_id, channel, action)"
            " VALUES (%s, 1, 'web', 'edit')",
            [((now - timedelta(days=age)).isoformat(),) for age in ages_days],
        )


def _count(auth_db: AccountsStore) -> int:
    return int(run(auth_db, "SELECT COUNT(*) FROM activity").fetchone()[0])


def test_the_prune_removes_entries_past_the_retention_and_keeps_newer_ones(
    auth_db: AccountsStore,
) -> None:
    """AE4."""
    _insert_old_rows(auth_db, [31, 29])

    assert prune_activity(auth_db, 30) == 1

    (row,) = run(auth_db, "SELECT at FROM activity").fetchall()
    age = datetime.now(UTC) - row["at"]
    assert timedelta(days=28) < age < timedelta(days=30)


def test_the_prune_deletes_2500_old_rows_in_three_batches(
    auth_db: AccountsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _insert_old_rows(auth_db, [40] * 2500 + [1])
    batches: list[int] = []
    original = activity._delete_batch  # pylint: disable=protected-access

    def counting(db: AccountsStore, cutoff: str, action: str | None) -> int:
        deleted = original(db, cutoff, action)
        batches.append(deleted)
        return deleted

    monkeypatch.setattr(activity, "_delete_batch", counting)

    assert prune_activity(auth_db, 30) == 2500

    assert batches == [1000, 1000, 500]
    assert _count(auth_db) == 1


@pytest.mark.parametrize("days", [36500, 10**9, 10**12, 10**30])
def test_a_huge_retention_removes_nothing_and_does_not_fail(
    auth_db: AccountsStore, days: int
) -> None:
    _insert_old_rows(auth_db, [4000, 1])

    assert prune_activity(auth_db, days) == 0

    assert _count(auth_db) == 2


def test_a_blank_retention_removes_nothing(auth_db: AccountsStore) -> None:
    _insert_old_rows(auth_db, [4000, 1])

    assert prune_activity(auth_db, None) == 0

    assert _count(auth_db) == 2


def _wait_until(check: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    pytest.fail("condition not met before timeout")


@pytest.fixture
def seeded_vault(vault: Path) -> Iterator[Path]:
    """A vault whose accounts database already holds a 31-day-old and a
    29-day-old entry."""
    seed = connect_accounts()
    _insert_old_rows(seed, [31, 29])
    yield vault


@pytest.fixture
def prune_env(seeded_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The log on with 30 days retention and the watcher off. Request it
    before `client`."""
    del seeded_vault
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")
    monkeypatch.setenv("CEREBRUM_ACTIVITY_RETENTION_DAYS", "30")


@pytest.mark.usefixtures("prune_env")
def test_the_prune_runs_at_startup_with_the_watcher_off(client: TestClient) -> None:
    """AE4."""
    assert not hasattr(client.app.state, "watcher_task")

    _wait_until(lambda: len(_rows(client)) == 1)

    assert not hasattr(client.app.state, "watcher_task")
    assert not client.app.state.activity_prune_task.done()  # type: ignore[attr-defined]


def test_the_prune_task_runs_while_the_log_is_off(client: TestClient) -> None:
    """Retention can be set in the app later, and entries already there are
    pruned while the log is off."""
    assert not client.app.state.activity_prune_task.done()  # type: ignore[attr-defined]


# Settings.


@pytest.mark.parametrize(
    ("raw", "expected"), [("", None), ("  ", None), ("30", 30)], ids=str
)
def test_retention_days_blank_means_keep_everything(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: int | None
) -> None:
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    monkeypatch.setenv("CEREBRUM_ACTIVITY_RETENTION_DAYS", raw)
    get_settings.cache_clear()

    assert Settings().cerebrum_activity_retention_days == expected  # type: ignore[call-arg]


def test_retention_days_below_one_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    monkeypatch.setenv("CEREBRUM_ACTIVITY_RETENTION_DAYS", "0")

    with pytest.raises(ValidationError, match="cerebrum_activity_retention_days"):
        Settings()  # type: ignore[call-arg]


def test_instance_settings_report_the_activity_switches(admin: TestClient) -> None:
    response = admin.get("/api/instance-settings")

    body = response.json()
    del body["fields"]
    assert body == {
        "main_vault_access": "write",
        "main_vault_access_env_var": None,
        "main_vault_access_fallback": "write",
        "admins_use_every_vault": True,
        "activity_log": True,
        "activity_retention_days": None,
        "server_timezone": server_timezone(),
        "vaults_dir": "",
        "vaults_dir_not_mounted": False,
    }


# The listing's queries use the indexes added for them (KTD7).


@pytest.mark.parametrize(
    ("clause", "value", "index"),
    [
        ("a.vault = %s", "hr", "activity_vault"),
        ("a.user_id = %s", 1, "activity_user"),
    ],
    ids=["vault", "account"],
)
def test_a_filtered_listing_uses_its_index(
    auth_db: AccountsStore, clause: str, value: object, index: str
) -> None:
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at)"
            " VALUES ('one', 'x', now()), ('many', 'x', now())"
        )
        # One entry in a thousand is of what the listing asks for.
        conn.execute(
            "INSERT INTO activity (at, user_id, channel, vault, action)"
            " SELECT now(), CASE WHEN rare THEN 1 ELSE 2 END, 'web',"
            " CASE WHEN rare THEN 'hr' ELSE 'work' END, 'edit'"
            " FROM (SELECT n % 1000 = 0 AS rare FROM generate_series(1, 5000) n) x"
        )
        conn.execute("ANALYZE activity")
        plan = conn.execute(
            f"EXPLAIN {activity_api._SELECT}"  # pylint: disable=protected-access
            f" WHERE {clause} AND a.id < %s ORDER BY a.id DESC LIMIT %s",
            (value, 5001, 51),
        ).fetchall()

    steps = " ".join(row["QUERY PLAN"] for row in plan)
    assert index in steps


def test_a_tick_that_changes_nothing_is_not_recorded(admin: TestClient) -> None:
    admin.put("/api/notes/a.md", content="- [ ] Buy")
    [task] = admin.get("/api/tasks").json()
    where = {"path": "a.md", "line": task["line"], "text": "Buy"}
    tick = {**where, "done": True, "date": "2026-10-26"}

    answers = [admin.post("/api/tasks/done", json=tick).json() for _ in range(3)]
    token = issue_test_access_token(admin)
    result = call_tool_over_http(admin, token, "set-task-done", tick)

    assert [answer["changed"] for answer in answers] == [True, False, False]
    assert result["structuredContent"]["changed"] is False
    assert [action for action, _ in _actions(admin)].count("task-done") == 1
