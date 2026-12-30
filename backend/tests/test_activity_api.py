"""Browsing and exporting the activity log (R13, KTD9): the JSON list with
its filters and cursor, the CSV export, and who may use either."""

from __future__ import annotations

import csv
import io
import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from cerebrum.api.activity import CSV_PAGE_SIZE, ActivityFilters, _csv_chunks
from cerebrum.auth_db import AccountsStore
from tests.mcp_test_support import _PASSWORD, issue_test_access_token
from tests.test_vault_routes import sign_up_member

_BASE = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)
_CHANGE = '{"field": "link_format", "new": "wikilink", "old": null}'


@pytest.fixture
def admin(client: TestClient) -> TestClient:
    """`client` signed in as the first account, an admin."""
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _auth_db(client: TestClient) -> AccountsStore:
    return client.app.state.auth_db  # type: ignore[attr-defined, no-any-return]


def _seed(  # pylint: disable=too-many-arguments
    client: TestClient,
    count: int = 1,
    *,
    user_id: int = 1,
    token_id: int | None = None,
    vault: str | None = "alpha",
    action: str = "edit",
    path: str | None = "note.md",
    detail: str | None = None,
    start: datetime = _BASE,
) -> None:
    """`count` rows one minute apart from `start`, oldest first."""
    auth_db = _auth_db(client)
    with auth_db.writing() as conn:
        conn.cursor().executemany(
            "INSERT INTO activity"
            " (at, user_id, token_id, channel, vault, action, path, detail)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    (start + timedelta(minutes=i)).isoformat(),
                    user_id,
                    token_id,
                    "web" if token_id is None else "api",
                    vault,
                    action,
                    path,
                    detail and Jsonb(json.loads(detail)),
                )
                for i in range(count)
            ],
        )


def _csv_rows(client: TestClient, query: str = "") -> list[list[str]]:
    response = client.get(f"/api/activity.csv{query}")
    assert response.status_code == 200, response.text
    return list(csv.reader(io.StringIO(response.text)))


# The list.


def test_an_empty_log_lists_nothing_and_reports_the_settings(
    admin: TestClient,
) -> None:
    body = admin.get("/api/activity").json()

    assert body == {
        "entries": [],
        "next_cursor": None,
        "enabled": False,
        "retention_days": None,
    }


def test_the_list_reports_the_log_switch_and_retention(client: TestClient) -> None:
    """The live settings, as set in the app."""
    client.headers.update(
        {"Authorization": f"Bearer {issue_test_access_token(client)}"}
    )
    changed = client.put(
        "/api/instance-settings",
        json={"activity_log": True, "activity_retention_days": 30},
    )
    assert changed.status_code == 200, changed.text

    body = client.get("/api/activity").json()

    assert (body["enabled"], body["retention_days"]) == (True, 30)


def test_entries_come_newest_first_with_account_and_token_names(
    admin: TestClient,
) -> None:
    _seed(admin, 2, action="edit", path="one.md")

    entries = admin.get("/api/activity").json()["entries"]

    assert [datetime.fromisoformat(e["at"]) for e in entries] == [
        _BASE + timedelta(minutes=1),
        _BASE,
    ]
    assert entries[0] | {"id": 0} == {
        "id": 0,
        "at": "2026-03-01T12:01:00Z",
        "user_id": 1,
        "username": "mcp-test-user",
        "user_active": True,
        "token_id": None,
        "token_name": None,
        "token_revoked_at": None,
        "channel": "web",
        "vault": "alpha",
        "action": "edit",
        "path": "one.md",
        "detail": None,
    }


def test_an_entry_carries_its_detail_as_an_object(admin: TestClient) -> None:
    _seed(admin, action="vault.preferences_changed", detail=_CHANGE, path=None)

    [entry] = admin.get("/api/activity").json()["entries"]

    assert entry["detail"] == {"field": "link_format", "old": None, "new": "wikilink"}


def test_a_change_made_in_settings_shows_what_changed(admin: TestClient) -> None:
    changed = admin.put("/api/instance-settings", json={"activity_retention_days": 30})
    assert changed.status_code == 200, changed.text

    entries = admin.get("/api/activity").json()["entries"]

    assert [(e["action"], e["detail"]) for e in entries] == [
        (
            "settings.changed",
            {"field": "activity_retention_days", "old": None, "new": 30},
        )
    ]


@pytest.mark.parametrize("stored", ["[1, 2]", "7", '"text"', "null"])
def test_a_detail_that_is_not_an_object_reads_as_none(
    admin: TestClient, stored: str
) -> None:
    _seed(admin, detail=stored)

    [entry] = admin.get("/api/activity").json()["entries"]

    assert entry["detail"] is None


def test_filters_by_vault_account_and_date_each_narrow_the_list(
    admin: TestClient,
) -> None:
    sign_up_member(admin)
    member_id = next(
        a["id"] for a in admin.get("/api/accounts").json() if a["username"] == "member"
    )
    _seed(admin, 3, vault="alpha", path="a.md")
    _seed(admin, 2, vault="beta", path="b.md", user_id=member_id)

    def paths(query: str) -> list[str]:
        return [e["path"] for e in admin.get(f"/api/activity{query}").json()["entries"]]

    assert len(paths("")) == 5
    assert set(paths("?vault=beta")) == {"b.md"}
    assert len(paths("?vault=beta")) == 2
    assert len(paths(f"?user_id={member_id}")) == 2
    assert len(paths("?vault=alpha&user_id=1")) == 3
    assert paths("?vault=alpha&user_id=" + str(member_id)) == []
    # since is inclusive, until exclusive; times may carry an offset.
    since = (_BASE + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    assert len(paths(f"?since={since}")) == 3
    until = (_BASE + timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
    assert len(paths(f"?until={until}")) == 4
    assert len(paths(f"?since={since}&until={until}")) == 2
    offset = "?since=2026-03-01T14:01:00%2B02:00&until=2026-03-01T14:02:00%2B02:00"
    assert len(paths(offset)) == 2


def test_filters_by_action_and_path_prefix(admin: TestClient) -> None:
    _seed(admin, 2, action="delete", path="old_a/x.md")
    _seed(admin, 1, action="edit", path="old_a/x.md")
    _seed(admin, 1, action="delete", path="oldXa/x.md")
    _seed(admin, 1, action="delete", path="Old_a/x.md")
    _seed(admin, 1, action="move", path="new/x.md", detail='{"from": "old_a/x.md"}')
    _seed(admin, 1, action="move", path="new/y.md", detail='{"from": "z.md"}')
    _seed(admin, 1, action="move", path="new/z.md", detail="[7]")
    _seed(admin, 1, action="settings", path=None, detail='{"from": "old_a/"}')

    def rows(query: str) -> list[tuple[str, str]]:
        entries = admin.get(f"/api/activity?{query}").json()["entries"]
        return [(e["action"], e["path"]) for e in entries]

    assert {action for action, _ in rows("action=delete")} == {"delete"}
    assert len(rows("action=delete")) == 4
    assert rows("action=del") == []
    # `_` and case are taken literally, and a move is found by its old path.
    assert rows("path=old_a/") == [
        ("move", "new/x.md"),
        ("edit", "old_a/x.md"),
        ("delete", "old_a/x.md"),
        ("delete", "old_a/x.md"),
    ]
    assert len(rows("path=new/")) == 3
    assert len(rows("path=old_a/&action=delete")) == 2


def test_the_cursor_pages_through_120_rows_in_pages_of_50(admin: TestClient) -> None:
    _seed(admin, 120)

    seen: list[int] = []
    sizes: list[int] = []
    cursor: int | None = None
    while True:
        query = "?limit=50" + ("" if cursor is None else f"&cursor={cursor}")
        body = admin.get(f"/api/activity{query}").json()
        sizes.append(len(body["entries"]))
        seen += [e["id"] for e in body["entries"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert sizes == [50, 50, 20]
    assert seen == sorted(seen, reverse=True)
    assert len(set(seen)) == 120


def test_the_default_page_holds_50_entries(admin: TestClient) -> None:
    _seed(admin, 51)

    body = admin.get("/api/activity").json()

    assert len(body["entries"]) == 50
    assert body["next_cursor"] is not None


def test_a_revoked_token_and_a_deactivated_account_keep_their_names(
    admin: TestClient,
) -> None:
    sign_up_member(admin)
    member_id = next(
        a["id"] for a in admin.get("/api/accounts").json() if a["username"] == "member"
    )
    created = admin.post("/api/tokens", json={"name": "bot"})
    token_id = created.json()["id"]
    _seed(admin, 1, token_id=token_id, path="by-token.md")
    _seed(admin, 1, user_id=member_id, path="by-member.md")
    assert admin.delete(f"/api/tokens/{token_id}").status_code == 204
    assert admin.post(f"/api/accounts/{member_id}/deactivate").status_code == 204

    entries = {e["path"]: e for e in admin.get("/api/activity").json()["entries"]}

    by_token = entries["by-token.md"]
    assert (by_token["token_name"], by_token["token_id"]) == ("bot", token_id)
    assert by_token["token_revoked_at"] is not None
    assert by_token["user_active"] is True
    by_member = entries["by-member.md"]
    assert (by_member["username"], by_member["user_active"]) == ("member", False)

    rows = _csv_rows(admin)
    by_path = {row[6]: row for row in rows[1:]}
    revoked_day = by_token["token_revoked_at"][:10]
    assert by_path["by-token.md"][2] == f"bot (revoked {revoked_day})"
    assert by_path["by-member.md"][1] == "member (deactivated)"


# Who may call it.


def test_a_member_is_refused_both_routes(admin: TestClient) -> None:
    member = sign_up_member(admin)

    for route in ("/api/activity", "/api/activity.csv"):
        response = admin.get(route, headers=member)
        assert response.status_code == 403, route


def test_a_read_only_admin_token_is_refused_both_routes(admin: TestClient) -> None:
    created = admin.post("/api/tokens", json={"name": "ro", "read_only": True})
    headers = {"Authorization": f"Bearer {created.json()['token']}"}

    for route in ("/api/activity", "/api/activity.csv"):
        response = admin.get(route, headers=headers)
        assert response.status_code == 403, route


def test_the_routes_need_a_sign_in(client: TestClient) -> None:
    assert client.get("/api/activity").status_code == 401
    assert client.get("/api/activity.csv").status_code == 401


# The CSV.


def test_the_csv_has_a_header_and_one_line_per_entry_with_utc_times(
    admin: TestClient,
) -> None:
    _seed(admin, 2, path="a.md")
    response = admin.get("/api/activity.csv")

    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert ",".join(rows[0]) == "time,account,token,channel,vault,action,path,detail"
    assert len(rows) == 3
    assert rows[1][0] == (_BASE + timedelta(minutes=1)).isoformat()
    assert rows[1][1:] == [rows[1][1], "session", "web", "alpha", "edit", "a.md", ""]


def test_the_csv_ends_each_line_with_the_detail_as_json(admin: TestClient) -> None:
    _seed(admin, action="vault.preferences_changed", detail=_CHANGE, path=None)

    rows = _csv_rows(admin)

    assert rows[1][-1] == _CHANGE
    assert json.loads(rows[1][-1]) == {
        "field": "link_format",
        "old": None,
        "new": "wikilink",
    }


def test_a_path_with_a_comma_or_quote_is_quoted(admin: TestClient) -> None:
    _seed(admin, 1, path='notes, "draft".md')

    assert 'alpha,edit,"notes, ""draft"".md"' in admin.get("/api/activity.csv").text
    assert _csv_rows(admin)[1][6] == 'notes, "draft".md'


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r"])
def test_a_cell_that_starts_like_a_formula_gets_a_leading_quote(
    admin: TestClient, lead: str
) -> None:
    _seed(admin, 1, path=f"{lead}SUM(A1).md")

    assert _csv_rows(admin)[1][6] == f"'{lead}SUM(A1).md"


def test_the_csv_follows_the_same_filters(admin: TestClient) -> None:
    _seed(admin, 2, vault="alpha")
    _seed(admin, 3, vault="beta")

    assert len(_csv_rows(admin, "?vault=beta")) == 4
    assert len(_csv_rows(admin, "?vault=alpha&user_id=1")) == 3
    assert len(_csv_rows(admin, "?user_id=99")) == 1
    _seed(admin, 1, action="delete", path="x/a.md")
    assert len(_csv_rows(admin, "?action=delete&path=x/")) == 2


def test_a_csv_of_over_1200_rows_comes_out_complete(admin: TestClient) -> None:
    _seed(admin, 1301)

    rows = _csv_rows(admin)

    assert len(rows) == 1302
    assert len({row[0] for row in rows[1:]}) == 1301


def test_the_csv_filters_apply_past_its_first_page(admin: TestClient) -> None:
    _seed(admin, 600, action="delete", path="x/a.md")
    _seed(admin, 10, action="edit", path="x/a.md", start=_BASE - timedelta(days=1))

    assert len(_csv_rows(admin, "?action=delete&path=x/")) == 601


def _all_connections_are_free(client: TestClient) -> bool:
    stats = client.app.state.database.get_stats()  # type: ignore[attr-defined]
    return bool(stats["pool_available"] == stats["pool_size"])


def test_the_csv_holds_no_connection_between_pages(
    admin: TestClient,
) -> None:
    _seed(admin, 1301)
    chunks = _csv_chunks(_auth_db(admin), ActivityFilters(None, None, None, None), None)

    first = next(chunks)

    # The download is part-way through, and would hold one until the end. The app
    # may be using another for a moment.
    until = time.monotonic() + 5
    while not _all_connections_are_free(admin):
        assert time.monotonic() < until
        time.sleep(0.01)
    login = admin.post(
        "/api/auth/login", json={"username": "mcp-test-user", "password": _PASSWORD}
    )
    assert login.status_code == 200
    rest = "".join(chunks)
    lines = (first + rest).splitlines()
    assert len(lines) == 1302
    assert first.count("\n") == CSV_PAGE_SIZE + 1
