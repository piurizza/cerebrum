"""Admins change the instance settings in the app: the activity log, its
retention and the time zone (R1, R3, R6, R7, R9; AE1, AE5, AE6). A variable
that sets one locks it, and every change is recorded."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cerebrum import activity
from cerebrum.activity import prune_to_current_retention
from cerebrum.api import instance_settings
from cerebrum.auth_db import AccountsStore
from cerebrum.settings_store import current_settings, rebuild_effective_settings
from tests.accounts_sql import in_transaction
from tests.settings_api_support import agent_headers
from tests.test_activity_log import _wait_until
from tests.test_vault_routes import sign_up_member

URL = "/api/instance-settings"


def _db(client: TestClient) -> AccountsStore:
    db: AccountsStore = client.app.state.auth_db  # type: ignore[attr-defined]
    return db


def _changes(client: TestClient) -> list[dict[str, object]]:
    """The `settings.changed` entries, oldest first, their details decoded."""
    with _db(client).reading() as conn:
        rows = conn.execute(
            "SELECT user_id, token_id, channel, vault, detail FROM activity"
            " WHERE action = 'settings.changed' ORDER BY id"
        ).fetchall()
    return [{**dict(row), "detail": row["detail"]} for row in rows]


def _details(client: TestClient) -> list[object]:
    return [change["detail"] for change in _changes(client)]


def _field(client: TestClient, name: str) -> dict[str, object]:
    response = client.get(URL)
    assert response.status_code == 200, response.text
    field: dict[str, object] = response.json()["fields"][name]
    return field


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _count(client: TestClient, where: str = "true") -> int:
    with _db(client).reading() as conn:
        row = conn.execute(f"SELECT COUNT(*) AS n FROM activity WHERE {where}")  # noqa: S608
        return int(row.fetchone()["n"])


def _insert_old_rows(client: TestClient, ages_days: list[int]) -> None:
    now = datetime.now(UTC)
    with _db(client).writing() as conn:
        conn.cursor().executemany(
            "INSERT INTO activity (at, user_id, channel, action)"
            " VALUES (%s, 1, 'web', 'edit')",
            [((now - timedelta(days=age)).isoformat(),) for age in ages_days],
        )


# Reading.


def test_the_fields_report_value_source_and_lock(
    authenticated_client: TestClient,
) -> None:
    body = authenticated_client.get(URL).json()

    assert body["fields"] == {
        "activity_log": {
            "value": False,
            "source": "default",
            "env_var": None,
            "locked": False,
            "shadowed": None,
            "fallback_value": False,
            "fallback_source": "default",
        },
        "activity_retention_days": {
            "value": 0,
            "source": "default",
            "env_var": None,
            "locked": False,
            "shadowed": None,
            "fallback_value": 0,
            "fallback_source": "default",
        },
        "token_max_days": {
            "value": 0,
            "source": "default",
            "env_var": None,
            "locked": False,
            "shadowed": None,
            "fallback_value": 0,
            "fallback_source": "default",
        },
        "timezone": {
            "value": "server",
            "source": "default",
            "env_var": None,
            "locked": False,
            "shadowed": None,
            "fallback_value": "server",
            "fallback_source": "default",
        },
    }
    assert body["activity_log"] is False
    assert body["activity_retention_days"] is None
    assert body["vaults_dir"] == ""
    assert body["vaults_dir_not_mounted"] is False


# AE1: an admin sets retention, and the change is recorded.


def test_an_admin_sets_retention_and_it_is_recorded_and_pruned(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    _insert_old_rows(admin, [120, 60])

    response = admin.put(URL, json={"activity_retention_days": 90})

    assert response.status_code == 200, response.text
    assert response.json()["activity_retention_days"] == 90
    field = response.json()["fields"]["activity_retention_days"]
    assert (field["value"], field["source"], field["locked"]) == (90, "stored", False)
    assert current_settings().activity_retention_days == 90
    assert _details(admin) == [
        {"field": "activity_retention_days", "old": None, "new": 90}
    ]
    (entry,) = _changes(admin)
    assert entry["channel"] == "web"
    assert entry["vault"] is None
    assert entry["user_id"] == 1
    # The next prune keeps the settings entry and the 60-day-old row.
    assert prune_to_current_retention(_db(admin)) == 1
    assert _count(admin) == 2


def test_a_partial_put_leaves_the_other_fields_alone(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert admin.put(URL, json={"activity_log": True}).status_code == 200

    assert admin.put(URL, json={"timezone": "Europe/Rome"}).status_code == 200

    assert _field(admin, "activity_log")["value"] is True
    assert _field(admin, "timezone")["value"] == "Europe/Rome"
    assert _field(admin, "activity_retention_days")["source"] == "default"


def test_an_unchanged_value_is_not_recorded_again(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert admin.put(URL, json={"activity_retention_days": 90}).status_code == 200

    assert admin.put(URL, json={"activity_retention_days": 90}).status_code == 200
    assert admin.put(URL, json={}).status_code == 200
    assert admin.put(URL, json={"timezone": None}).status_code == 200

    assert len(_changes(admin)) == 1


def test_null_clears_the_stored_value_and_records_it(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert admin.put(URL, json={"activity_retention_days": 90}).status_code == 200

    response = admin.put(URL, json={"activity_retention_days": None})

    assert response.status_code == 200, response.text
    field = response.json()["fields"]["activity_retention_days"]
    assert (field["value"], field["source"]) == (0, "default")
    assert response.json()["activity_retention_days"] is None
    assert _details(admin)[-1] == {
        "field": "activity_retention_days",
        "old": 90,
        "new": None,
    }


def test_zero_keeps_entries_forever_and_server_is_the_servers_zone(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client

    response = admin.put(URL, json={"activity_retention_days": 0, "timezone": "server"})

    assert response.status_code == 200, response.text
    fields = response.json()["fields"]
    assert (
        fields["activity_retention_days"]["value"],
        fields["timezone"]["value"],
    ) == (
        0,
        "server",
    )
    assert fields["timezone"]["source"] == "stored"
    assert response.json()["activity_retention_days"] is None
    assert current_settings().activity_retention_days is None


@pytest.mark.parametrize(
    "body",
    [
        {"timezone": "Mars/Olympus"},
        {"timezone": ""},
        {"activity_retention_days": -1},
        {"activity_retention_days": 36501},
        {"activity_retention_days": 10**30},
        {"activity_retention_days": "ninety"},
        {"activity_retention_days": True},
        {"activity_log": "yes"},
    ],
    ids=str,
)
def test_invalid_values_are_422_and_change_nothing(
    authenticated_client: TestClient, body: dict[str, object]
) -> None:
    response = authenticated_client.put(URL, json=body)

    assert response.status_code == 422, response.text
    assert _changes(authenticated_client) == []


def test_the_longest_retention_is_accepted(authenticated_client: TestClient) -> None:
    admin = authenticated_client
    response = admin.put(URL, json={"activity_retention_days": 36500})

    assert response.status_code == 200, response.text
    assert current_settings().activity_retention_days == 36500
    # A pass with it deletes nothing and does not fail.
    assert prune_to_current_retention(_db(admin)) == 0


def test_a_failure_resolving_the_snapshot_rolls_the_change_back(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = authenticated_client
    # The next request looks whether another process changed something too.
    admin.get("/api/vaults")
    before = current_settings()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the tables could not be read")

    monkeypatch.setattr(instance_settings, "resolve_effective_settings", boom)

    with pytest.raises(RuntimeError, match="could not be read"):
        admin.put(URL, json={"activity_log": True})

    # Nothing committed, nothing published, and the lock is free again.
    assert current_settings() is before
    assert _changes(admin) == []
    monkeypatch.undo()
    assert _field(admin, "activity_log")["source"] == "default"


def test_the_snapshot_is_published_only_after_the_commit(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = authenticated_client
    db = _db(admin)
    seen: list[bool] = []
    real = instance_settings.apply_effective_settings

    def checking(*args: object, **kwargs: object) -> None:
        seen.append(in_transaction(db))
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(instance_settings, "apply_effective_settings", checking)

    assert admin.put(URL, json={"activity_log": True}).status_code == 200

    assert seen == [False]


def test_a_bad_value_among_good_ones_changes_none_of_them(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.put(
        URL, json={"activity_log": True, "timezone": "Mars/Olympus"}
    )

    assert response.status_code == 422
    assert _field(authenticated_client, "activity_log")["source"] == "default"


def test_the_new_zone_is_what_the_snapshot_uses(
    authenticated_client: TestClient,
) -> None:
    assert (
        authenticated_client.put(URL, json={"timezone": "Asia/Tokyo"}).status_code
        == 200
    )

    # 23:30 UTC on the 26th is already the 27th in Tokyo.
    moment = datetime(2026, 10, 26, 23, 30, tzinfo=UTC)
    assert current_settings().vault_date(moment).isoformat() == "2026-10-27"


# R9, AE6: only a person who is an admin.


def test_a_person_who_is_not_an_admin_is_refused(
    authenticated_client: TestClient,
) -> None:
    member = sign_up_member(authenticated_client)

    response = authenticated_client.put(
        URL, json={"activity_log": True}, headers=member
    )

    assert response.status_code == 403
    assert _changes(authenticated_client) == []


@pytest.mark.parametrize("admin_flag", [False, True], ids=["agent", "admin-flag"])
def test_an_agents_token_is_refused_even_with_an_admin_flag(
    authenticated_client: TestClient, admin_flag: bool
) -> None:
    """AE6."""
    headers = agent_headers(authenticated_client, admin_flag=admin_flag)

    response = authenticated_client.put(
        URL, json={"activity_log": True}, headers=headers
    )

    assert response.status_code == 403, response.text
    assert _changes(authenticated_client) == []
    assert _field(authenticated_client, "activity_log")["source"] == "default"


def test_a_read_only_token_is_refused(authenticated_client: TestClient) -> None:
    created = authenticated_client.post(
        "/api/tokens", json={"name": "ro", "read_only": True}
    )
    assert created.status_code == 201, created.text

    response = authenticated_client.put(
        URL, json={"activity_log": True}, headers=_bearer(created.json()["token"])
    )

    assert response.status_code == 403
    assert _changes(authenticated_client) == []


def test_a_persons_api_token_is_named_in_the_entry(
    authenticated_client: TestClient,
) -> None:
    created = authenticated_client.post("/api/tokens", json={"name": "script"})
    assert created.status_code == 201, created.text

    response = authenticated_client.put(
        URL, json={"timezone": "UTC"}, headers=_bearer(created.json()["token"])
    )

    assert response.status_code == 200, response.text
    (entry,) = _changes(authenticated_client)
    assert entry["channel"] == "api"
    assert entry["token_id"] == created.json()["id"]


# R3: a variable locks the field.


@pytest.fixture
def locked_retention(monkeypatch: pytest.MonkeyPatch) -> None:
    """`CEREBRUM_ACTIVITY_RETENTION_DAYS=30`. Request it before `client`."""
    monkeypatch.setenv("CEREBRUM_ACTIVITY_RETENTION_DAYS", "30")


def _store_under_the_lock(client: TestClient, days: int) -> None:
    """A retention saved in the app earlier, as an older run would have."""
    with _db(client).writing() as conn:
        conn.execute(
            "UPDATE instance_settings SET activity_retention_days = %s", (days,)
        )
        rebuild_effective_settings(client.app, conn)  # type: ignore[arg-type]


@pytest.mark.usefixtures("locked_retention")
def test_a_value_on_a_locked_field_is_409_naming_the_variable(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.put(
        URL, json={"activity_retention_days": 90, "timezone": "UTC"}
    )

    assert response.status_code == 409
    assert "CEREBRUM_ACTIVITY_RETENTION_DAYS" in response.json()["detail"]
    # Nothing else in the request was applied.
    assert _field(authenticated_client, "timezone")["source"] == "default"
    assert _changes(authenticated_client) == []
    field = _field(authenticated_client, "activity_retention_days")
    assert (field["value"], field["source"], field["locked"]) == (30, "env", True)
    assert field["env_var"] == "CEREBRUM_ACTIVITY_RETENTION_DAYS"


@pytest.mark.usefixtures("locked_retention")
def test_null_on_a_locked_field_clears_the_shadowed_value(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    _store_under_the_lock(admin, 90)
    field = _field(admin, "activity_retention_days")
    assert (field["value"], field["shadowed"]) == (30, 90)

    response = admin.put(URL, json={"activity_retention_days": None})

    assert response.status_code == 200, response.text
    field = response.json()["fields"]["activity_retention_days"]
    assert (field["value"], field["source"], field["shadowed"]) == (30, "env", None)
    assert _details(admin) == [
        {"field": "activity_retention_days", "old": 90, "new": None}
    ]


@pytest.mark.usefixtures("locked_retention")
def test_other_fields_stay_editable_beside_a_locked_one(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.put(URL, json={"timezone": "Europe/Rome"})

    assert response.status_code == 200, response.text
    assert response.json()["fields"]["timezone"]["source"] == "stored"


# R6: settings changes are always recorded; notes only while the log is on.


def test_switching_the_log_on_and_off_records_both_changes(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client

    assert admin.put(URL, json={"activity_log": True}).status_code == 200
    assert admin.put(URL, json={"activity_log": False}).status_code == 200

    assert _details(admin) == [
        {"field": "activity_log", "old": None, "new": True},
        {"field": "activity_log", "old": True, "new": False},
    ]


def test_a_change_while_the_log_is_off_is_still_recorded(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert _field(admin, "activity_log")["value"] is False

    assert admin.put(URL, json={"activity_retention_days": 7}).status_code == 200

    assert _details(admin) == [
        {"field": "activity_retention_days", "old": None, "new": 7}
    ]


def test_each_changed_field_gets_its_own_entry(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.put(
        URL, json={"activity_log": True, "timezone": "UTC"}
    )

    assert response.status_code == 200, response.text
    assert sorted(d["field"] for d in _details(authenticated_client)) == [  # type: ignore[index,call-overload]
        "activity_log",
        "timezone",
    ]


def test_note_actions_follow_the_switch_without_a_restart(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    edits = "action = 'edit'"
    assert admin.put("/api/notes/a.md", content="x").status_code == 200
    assert _count(admin, edits) == 0

    assert admin.put(URL, json={"activity_log": True}).status_code == 200
    assert admin.put("/api/notes/b.md", content="x").status_code == 200
    assert _count(admin, "path = 'b.md'") == 1

    assert admin.put(URL, json={"activity_log": False}).status_code == 200
    assert admin.put("/api/notes/c.md", content="x").status_code == 200
    assert _count(admin, "path = 'c.md'") == 0


# The Activity tab follows at once.


def test_the_activity_tab_reflects_a_put_immediately(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert admin.get("/api/activity").json()["enabled"] is False

    assert (
        admin.put(
            URL, json={"activity_log": True, "activity_retention_days": 14}
        ).status_code
        == 200
    )

    page = admin.get("/api/activity").json()
    assert (page["enabled"], page["retention_days"]) == (True, 14)


# R7, AE5: the prune follows the live settings.


@pytest.fixture
def quick_prune(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prune passes a few times a second. Request it before `client`."""
    monkeypatch.setattr(activity, "PRUNE_INTERVAL_SECONDS", 0.05)


@pytest.mark.usefixtures("quick_prune")
def test_retention_set_after_startup_prunes_without_a_restart(
    authenticated_client: TestClient,
) -> None:
    """AE5: the log was off at startup."""
    admin = authenticated_client
    _insert_old_rows(admin, [40, 10])
    time.sleep(0.3)
    assert _count(admin, "action = 'edit'") == 2, "no retention yet: nothing pruned"

    response = admin.put(
        URL, json={"activity_log": True, "activity_retention_days": 30}
    )

    assert response.status_code == 200, response.text
    _wait_until(lambda: _count(admin, "action = 'edit'") == 1)
    assert _count(admin, "action = 'settings.changed'") == 2


@pytest.mark.usefixtures("quick_prune")
def test_pruning_continues_while_the_log_is_off(
    authenticated_client: TestClient,
) -> None:
    admin = authenticated_client
    assert admin.put(URL, json={"activity_retention_days": 30}).status_code == 200
    assert _field(admin, "activity_log")["value"] is False

    _insert_old_rows(admin, [40])

    _wait_until(lambda: _count(admin, "action = 'edit'") == 0)


@pytest.mark.usefixtures("quick_prune")
def test_keep_forever_skips_the_pass(authenticated_client: TestClient) -> None:
    admin = authenticated_client
    assert admin.put(URL, json={"activity_retention_days": 0}).status_code == 200

    _insert_old_rows(admin, [4000])
    time.sleep(0.3)

    assert _count(admin, "action = 'edit'") == 1
