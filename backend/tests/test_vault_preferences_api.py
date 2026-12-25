"""A vault's maintainers and admins edit its note preferences in the app, and
anyone who can read the vault sees what applies (R2-R5, R9; AE2, AE3, AE6).
A variable that sets a field locks it for that vault, and every change is
recorded."""

from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi.testclient import TestClient

from cerebrum.api import vault_preferences
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings_store import current_settings, rebuild_effective_settings
from tests.mcp_test_support import call_tool_over_http, issue_test_access_token
from tests.settings_api_support import accounts_db, agent_headers, person_with_role

# The names of the four fields, and the shape of one field's report.
_FIELDS = {
    "daily_note_folder",
    "templates_folder",
    "link_format",
    "home_note",
    "daily_heading",
}


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The main vault, `work` (its own `templates_folder` set in
    `CEREBRUM_VAULTS`) and a read-only `archive`, with a base folder for vaults
    made in the app. Request it before `client`."""
    base = tmp_path / "vaults"
    base.mkdir()
    folders = {name: tmp_path / name for name in ("work", "archive")}
    for folder in folders.values():
        folder.mkdir()
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(base))
    monkeypatch.setenv(
        "CEREBRUM_VAULTS",
        json.dumps(
            [
                {
                    "name": "work",
                    "path": str(folders["work"]),
                    "templates_folder": "work-tpl",
                },
                {
                    "name": "archive",
                    "path": str(folders["archive"]),
                    "read_only": True,
                    "index_path": str(tmp_path / "archive.db"),
                },
            ]
        ),
    )


@pytest.fixture
def admin(served: None, client: TestClient) -> TestClient:
    """`client` signed in as the first account, an admin, with a vault
    `support` made in the app."""
    del served
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    assert client.post("/api/vaults", json={"name": "support"}).status_code == 201
    return client


class Person(NamedTuple):
    id: int
    session: dict[str, str]


def _person(admin: TestClient, username: str, vault: str, role: str) -> Person:
    user_id, session = person_with_role(admin, username, vault, role)
    return Person(id=user_id, session=session)


def _url(vault: str) -> str:
    return f"/api/vaults/{vault}/preferences"


def _field(admin: TestClient, vault: str, name: str) -> dict[str, object]:
    response = admin.get(_url(vault))
    assert response.status_code == 200, response.text
    field: dict[str, object] = response.json()[name]
    return field


def _changes(admin: TestClient, vault: str | None = None) -> list[dict[str, object]]:
    """The `vault.preferences_changed` entries, oldest first, details decoded."""
    with auth_write_lock:
        rows = (
            accounts_db(admin)
            .execute(
                "SELECT user_id, token_id, channel, vault, detail FROM activity"
                " WHERE action = 'vault.preferences_changed' ORDER BY id"
            )
            .fetchall()
        )
    return [
        {**dict(row), "detail": json.loads(row["detail"])}
        for row in rows
        if vault is None or row["vault"] == vault
    ]


def _store(admin: TestClient, sql: str, *params: object) -> None:
    """A write straight into the accounts database followed by a rebuild, as
    a change made while the variable was not set would leave it."""
    app = admin.app
    with auth_write_lock, app.state.auth_db:  # type: ignore[attr-defined]
        app.state.auth_db.execute(sql, params)  # type: ignore[attr-defined]
        rebuild_effective_settings(app, app.state.auth_db)  # type: ignore[arg-type,attr-defined]


def _vault_id(admin: TestClient, key: str) -> int:
    with auth_write_lock:
        row = (
            accounts_db(admin)
            .execute(
                "SELECT id FROM vaults WHERE key = ? AND removed_at IS NULL", (key,)
            )
            .fetchone()
        )
    return int(row[0])


# Reading.


def test_the_fields_report_value_source_and_lock(admin: TestClient) -> None:
    body = admin.get(_url("support")).json()

    assert set(body) == _FIELDS
    assert body["templates_folder"] == {
        "value": "templates",
        "source": "default",
        "env_var": None,
        "locked": False,
        "shadowed": None,
        "fallback_value": "templates",
        "fallback_source": "default",
    }
    assert body["link_format"]["value"] == "markdown"
    assert body["home_note"]["value"] == ""


def test_a_vault_defined_in_the_environment_reports_its_own_entry(
    admin: TestClient,
) -> None:
    assert _field(admin, "work", "templates_folder") == {
        "value": "work-tpl",
        "source": "env",
        "env_var": "CEREBRUM_VAULTS",
        "locked": True,
        "shadowed": None,
        "fallback_value": "work-tpl",
        "fallback_source": "env",
    }
    assert _field(admin, "work", "daily_note_folder")["locked"] is False


@pytest.mark.parametrize("name", ["default", "support", "archive"])
def test_a_reader_sees_the_preferences(admin: TestClient, name: str) -> None:
    reader = _person(admin, "rita", name, "read")

    response = admin.get(_url(name), headers=reader.session)

    assert response.status_code == 200, response.text
    assert set(response.json()) == _FIELDS


def test_a_vault_the_caller_cannot_see_is_a_404_like_an_unknown_one(
    admin: TestClient,
) -> None:
    # `work` gives nobody without a rule anything.
    stranger = _person(admin, "sam", "support", "read")

    hidden = admin.get(_url("work"), headers=stranger.session)
    unknown = admin.get(_url("nowhere"), headers=stranger.session)
    put = admin.put(_url("work"), json={"home_note": "a.md"}, headers=stranger.session)

    assert (hidden.status_code, unknown.status_code, put.status_code) == (404,) * 3
    assert hidden.json() == unknown.json() == put.json()


# AE3: a maintainer sets a vault's preferences, and only that vault's.


def test_a_maintainer_sets_templates_for_their_vault_and_it_is_recorded(
    admin: TestClient,
) -> None:
    maintainer = _person(admin, "mia", "support", "maintainer")

    response = admin.put(
        _url("support"), json={"templates_folder": " tpl/ "}, headers=maintainer.session
    )

    assert response.status_code == 200, response.text
    assert response.json()["templates_folder"] == {
        "value": "tpl",
        "source": "stored",
        "env_var": None,
        "locked": False,
        "shadowed": None,
        "fallback_value": "templates",
        "fallback_source": "default",
    }
    assert admin.app.state.vaults["support"].config.templates_folder == "tpl"  # type: ignore[attr-defined]
    assert _field(admin, "default", "templates_folder")["value"] == "templates"
    assert [(c["user_id"], c["channel"], c["vault"]) for c in _changes(admin)] == [
        (maintainer.id, "web", "support")
    ]
    assert _changes(admin)[0]["detail"] == {
        "field": "templates_folder",
        "old": None,
        "new": "tpl",
    }


def test_the_main_vaults_stored_preferences_never_reach_another_vault(
    admin: TestClient,
) -> None:
    maintainer = _person(admin, "max", "default", "maintainer")

    response = admin.put(
        _url("default"),
        json={"templates_folder": "main-tpl", "home_note": "start"},
        headers=maintainer.session,
    )

    assert response.status_code == 200, response.text
    assert _field(admin, "default", "templates_folder")["value"] == "main-tpl"
    assert _field(admin, "support", "templates_folder")["value"] == "templates"
    assert _field(admin, "support", "home_note")["value"] == ""
    assert _field(admin, "default", "home_note")["value"] == "start.md"


def test_an_admin_who_is_not_a_member_may_edit(admin: TestClient) -> None:
    response = admin.put(_url("support"), json={"daily_note_folder": "journal"})

    assert response.status_code == 200, response.text
    assert response.json()["daily_note_folder"]["value"] == "journal"


def test_a_maintainer_of_a_read_only_vault_may_edit_its_preferences(
    admin: TestClient,
) -> None:
    keeper = _person(admin, "kim", "archive", "maintainer")

    response = admin.put(
        _url("archive"), json={"home_note": "index.md"}, headers=keeper.session
    )

    assert response.status_code == 200, response.text
    assert response.json()["home_note"]["value"] == "index.md"


def test_a_person_below_maintainer_is_refused(admin: TestClient) -> None:
    writer = _person(admin, "wes", "support", "write")

    response = admin.put(
        _url("support"), json={"home_note": "a.md"}, headers=writer.session
    )

    assert response.status_code == 403
    assert "maintainer" in response.json()["detail"]
    assert _field(admin, "support", "home_note")["value"] == ""


# AE6: an agent never changes preferences, and neither does a read-only token.


@pytest.mark.parametrize("admin_flag", [False, True])
def test_an_agent_is_refused_even_with_an_admin_flag(
    admin: TestClient, admin_flag: bool
) -> None:
    bot = agent_headers(admin, "support", admin_flag=admin_flag)

    response = admin.put(_url("support"), json={"home_note": "a.md"}, headers=bot)

    assert response.status_code == 403
    assert _field(admin, "support", "home_note")["value"] == ""
    assert _changes(admin) == []


def test_a_read_only_token_is_refused(admin: TestClient) -> None:
    owner = _person(admin, "olga", "support", "owner")
    made = admin.post(
        "/api/tokens",
        json={"name": "ro", "read_only": True},
        headers=owner.session,
    )
    headers = {"Authorization": f"Bearer {made.json()['token']}"}

    put = admin.put(_url("support"), json={"home_note": "a.md"}, headers=headers)

    assert put.status_code == 403
    assert admin.get(_url("support"), headers=headers).status_code == 200


# What a PUT does.


def test_a_partial_change_leaves_other_fields_alone_and_null_clears(
    admin: TestClient,
) -> None:
    admin.put(
        _url("support"), json={"daily_note_folder": "journal", "home_note": "a.md"}
    )

    response = admin.put(_url("support"), json={"home_note": None})

    body = response.json()
    assert body["daily_note_folder"]["value"] == "journal"
    assert body["home_note"] == {
        "value": "",
        "source": "default",
        "env_var": None,
        "locked": False,
        "shadowed": None,
        "fallback_value": "",
        "fallback_source": "default",
    }
    assert [c["detail"] for c in _changes(admin)] == [
        {"field": "daily_note_folder", "old": None, "new": "journal"},
        {"field": "home_note", "old": None, "new": "a.md"},
        {"field": "home_note", "old": "a.md", "new": None},
    ]


def test_a_blank_value_clears_a_stored_one(admin: TestClient) -> None:
    admin.put(_url("support"), json={"templates_folder": "tpl"})

    response = admin.put(_url("support"), json={"templates_folder": "  "})

    assert response.json()["templates_folder"]["source"] == "default"


def test_a_change_that_changes_nothing_records_nothing(admin: TestClient) -> None:
    admin.put(_url("support"), json={"link_format": "wikilink"})

    admin.put(_url("support"), json={"link_format": "wikilink"})
    admin.put(_url("support"), json={})

    assert len(_changes(admin)) == 1


def test_changes_are_recorded_whatever_the_activity_log_says(admin: TestClient) -> None:
    assert current_settings().instance.activity_log.value is False

    admin.put(_url("support"), json={"link_format": "wikilink"})

    assert len(_changes(admin, "support")) == 1


def test_a_path_no_file_name_can_hold_is_a_422(admin: TestClient) -> None:
    response = admin.put(
        _url("support"),
        content=b'{"daily_note_folder": "a\\ud800"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422, response.text
    assert "daily_note_folder" in response.json()["detail"]
    assert _changes(admin) == []


def test_the_longest_name_a_file_system_holds_is_accepted(admin: TestClient) -> None:
    response = admin.put(_url("support"), json={"daily_note_folder": "x" * 255})

    assert response.status_code == 200, response.text


def test_an_unknown_link_format_is_a_422(admin: TestClient) -> None:
    response = admin.put(_url("support"), json={"link_format": "html"})

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("templates_folder", "../outside"),
        ("daily_note_folder", "a/../b"),
        ("templates_folder", "/etc"),
        ("daily_note_folder", "/"),
        ("templates_folder", ".cerebrum"),
        ("daily_note_folder", "notes/.git"),
        ("home_note", "../escape.md"),
        ("home_note", "/abs.md"),
        ("home_note", ".cerebrum/x"),
        ("daily_note_folder", "notes\x00x"),
        ("templates_folder", "a\tb"),
        ("home_note", "index\x07.md"),
        ("home_note", "x\x00"),
        # Longer than a file system holds: every daily note would then fail.
        ("daily_note_folder", "x" * 256),
        ("templates_folder", "é" * 128),
        ("home_note", "x" * 253),  # 256 bytes once ".md" is added
        ("templates_folder", "/".join(["x" * 200] * 6)),
    ],
)
def test_a_bad_path_is_a_422_and_nothing_is_written(
    admin: TestClient, field: str, value: str
) -> None:
    response = admin.put(
        _url("support"), json={field: value, "link_format": "wikilink"}
    )

    assert response.status_code == 422, response.text
    assert field in response.json()["detail"]
    assert _field(admin, "support", "link_format")["source"] == "default"
    assert _changes(admin) == []


def test_a_failure_resolving_the_snapshot_rolls_the_change_back(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = current_settings()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the tables could not be read")

    monkeypatch.setattr(vault_preferences, "resolve_effective_settings", boom)

    with pytest.raises(RuntimeError, match="could not be read"):
        admin.put(_url("support"), json={"link_format": "wikilink"})

    assert current_settings() is before
    assert _changes(admin) == []
    monkeypatch.undo()
    assert _field(admin, "support", "link_format")["source"] == "default"


def test_the_snapshot_is_published_only_after_the_commit(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = accounts_db(admin)
    seen: list[bool] = []
    real = vault_preferences.apply_effective_settings

    def checking(*args: object, **kwargs: object) -> None:
        seen.append(db.in_transaction)
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(vault_preferences, "apply_effective_settings", checking)

    assert (
        admin.put(_url("support"), json={"link_format": "wikilink"}).status_code == 200
    )

    assert seen == [False]


# AE2 and R4: a variable locks a field, for that vault only.


@pytest.fixture
def wikilink_on_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """The main vault's link format is set on the server; request it before
    `admin`."""
    monkeypatch.setenv("CEREBRUM_LINK_FORMAT", "wikilink")


@pytest.mark.usefixtures("wikilink_on_the_server")
def test_a_field_the_main_vaults_variable_sets_is_locked_there(
    admin: TestClient,
) -> None:
    assert _field(admin, "default", "link_format") == {
        "value": "wikilink",
        "source": "env",
        "env_var": "CEREBRUM_LINK_FORMAT",
        "locked": True,
        "shadowed": None,
        "fallback_value": "wikilink",
        "fallback_source": "env",
    }

    response = admin.put(_url("default"), json={"link_format": "markdown"})

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "link_format is set on the server by CEREBRUM_LINK_FORMAT: "
        "remove that variable to change it here"
    )
    assert _changes(admin) == []
    # An unlocked field of the same vault still changes.
    assert admin.put(_url("default"), json={"home_note": "a.md"}).status_code == 200


@pytest.mark.usefixtures("wikilink_on_the_server")
def test_null_clears_the_value_stored_under_a_lock(admin: TestClient) -> None:
    _store(
        admin,
        "INSERT INTO vault_preferences (vault_id, link_format) VALUES (?, 'markdown')",
        _vault_id(admin, "@main"),
    )
    locked = _field(admin, "default", "link_format")
    assert (locked["value"], locked["shadowed"]) == ("wikilink", "markdown")

    response = admin.put(_url("default"), json={"link_format": None})

    assert response.status_code == 200, response.text
    assert response.json()["link_format"]["shadowed"] is None
    assert response.json()["link_format"]["value"] == "wikilink"
    assert _changes(admin)[0]["detail"] == {
        "field": "link_format",
        "old": "markdown",
        "new": None,
    }


@pytest.mark.usefixtures("wikilink_on_the_server")
def test_another_vault_inherits_the_main_vaults_variable_and_stays_editable(
    admin: TestClient,
) -> None:
    inherited = _field(admin, "support", "link_format")
    assert (inherited["value"], inherited["source"], inherited["locked"]) == (
        "wikilink",
        "inherited",
        False,
    )

    response = admin.put(_url("support"), json={"link_format": "markdown"})

    assert response.status_code == 200, response.text
    assert response.json()["link_format"]["source"] == "stored"
    assert _field(admin, "default", "link_format")["value"] == "wikilink"


def test_a_key_in_a_vaults_environment_entry_is_locked_and_the_others_are_not(
    admin: TestClient,
) -> None:
    locked = admin.put(_url("work"), json={"templates_folder": "other"})
    free = admin.put(_url("work"), json={"daily_note_folder": "journal"})

    assert locked.status_code == 409
    assert "CEREBRUM_VAULTS" in locked.json()["detail"]
    assert "templates_folder" in locked.json()["detail"]
    assert free.status_code == 200, free.text
    assert free.json()["daily_note_folder"]["value"] == "journal"
    assert free.json()["templates_folder"]["value"] == "work-tpl"


def test_a_failed_change_writes_nothing_of_the_same_request(admin: TestClient) -> None:
    response = admin.put(
        _url("work"), json={"daily_note_folder": "journal", "templates_folder": "x"}
    )

    assert response.status_code == 409
    assert _field(admin, "work", "daily_note_folder")["source"] == "default"
    assert _changes(admin) == []


# The reads the web app and agents use follow a change at once.


def test_vault_settings_serves_the_stored_preferences_in_its_shape(
    admin: TestClient,
) -> None:
    admin.put(
        _url("support"),
        json={
            "templates_folder": "tpl",
            "link_format": "wikilink",
            "home_note": "start",
        },
    )

    response = admin.get("/api/v/support/vault-settings")

    assert response.json() == {
        "daily_note_folder": "daily",
        "templates_folder": "tpl",
        "link_format": "wikilink",
        "home_note": "start.md",
        "daily_heading": "",
        "read_only": False,
    }
    # The main vault's own read is untouched.
    assert admin.get("/api/vault-settings").json()["templates_folder"] == "templates"


def test_mcp_list_vaults_reports_the_new_link_format_without_a_restart(
    admin: TestClient,
) -> None:
    token = str(admin.headers["Authorization"]).removeprefix("Bearer ")

    def formats() -> dict[str, str]:
        result = call_tool_over_http(admin, token, "list-vaults", {})
        assert not result["isError"], result
        return {
            vault["name"]: vault["link_format"]
            for vault in result["structuredContent"]["result"]
        }

    before = formats()
    assert (
        admin.put(_url("support"), json={"link_format": "wikilink"}).status_code == 200
    )

    assert before["support"] == "markdown"
    assert formats() == {**before, "support": "wikilink"}
    assert admin.get("/api/vaults").json()[-1]["link_format"] == "wikilink"


def test_the_heading_of_a_daily_note_follows_the_preference(
    admin: TestClient,
) -> None:
    for refused in ("a\nb", "x" * 101, "\ud800"):
        body = json.dumps({"daily_heading": refused})
        put = admin.put(_url("default"), content=body)
        assert put.status_code == 422, refused
    put = admin.put(_url("default"), json={"daily_heading": " [Log] D MMMM "})
    assert put.json()["daily_heading"]["value"] == "[Log] D MMMM"
    task = {"text": "Buy", "date": "2026-10-26"}
    added = admin.post("/api/tasks", json=task).json()
    assert added["task"]["heading"] == "Log 26 October"
    own = {**task, "date": "2026-10-27", "heading": "Mine"}
    assert admin.post("/api/tasks", json=own).json()["task"]["heading"] == "Mine"
    cleared = admin.put(_url("default"), json={"daily_heading": ""})
    assert cleared.json()["daily_heading"]["value"] == ""
