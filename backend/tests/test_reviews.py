"""Setting a note's properties, and the lists of notes to read again."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.accounts import vault_policy
from cerebrum.accounts.vault_access import rule_key
from cerebrum.index.db import list_notes
from cerebrum.index.indexer import rebuild_index
from cerebrum.mcp.context import get_auth_db
from cerebrum.review_due import review_due
from tests.mcp_test_support import call_tool_over_http

TODAY = datetime.now(UTC).date()


def _day(ago: int) -> str:
    return (TODAY - timedelta(days=ago)).isoformat()


@pytest.fixture(name="client")
def client_fixture(authenticated_client: TestClient) -> TestClient:
    return authenticated_client


def _put(client: TestClient, path: str, content: str) -> dict[str, Any]:
    response = client.put(f"/api/notes/{path}", content=content)
    assert response.status_code == 200, response.text
    note: dict[str, Any] = response.json()
    return note


def _set(client: TestClient, note: dict[str, Any], **values: object) -> Any:
    return client.patch(
        f"/api/notes/{note['path']}/properties",
        json={"set": values, "base_version": note["version"]},
    )


def test_properties_are_set_and_the_rest_stays(client: TestClient) -> None:
    text = (
        "---\n# the plan\nStatus:   open  # for now\nowner: ann\ntags: [a,  b]\n---\n"
        "\nText\n"
    )
    note = _put(client, "a.md", text)
    answer = _set(client, note, status="done", owner=None, due="2027-01-15", n=2)
    assert answer.status_code == 200, answer.text
    kept, _, stamps = answer.json()["content"].partition("due:")
    # The key keeps its capitals and its comment.
    assert kept.startswith("---\n# the plan\nStatus:   done  # for now\ntags: [a,  b]")
    assert "owner" not in kept
    assert stamps.startswith(" 2027-01-15\nn: 2\n---\n\nText\n")
    found = client.get("/api/search", params={"q": "status:done due<2027-02-01"})
    assert [hit["path"] for hit in found.json()] == ["a.md"]


@pytest.mark.parametrize(
    "content",
    [
        "no frontmatter",
        "---\nstatus:\n  - a\n  - b\nz: 1\n---\ntext",
        "---\n{status: old, z: 1}\n---\ntext",
        '---\nstatus: "two\n  lines"\n---\ntext',
        "---\nstatus:\n---\ntext",
    ],
)
def test_any_shape_of_frontmatter_can_be_changed(
    client: TestClient, content: str
) -> None:
    note = _put(client, "a.md", content)
    changed = _set(client, note, status="a: b # c").json()
    hits = client.get("/api/search", params={"q": 'status:"a: b # c"'}).json()
    assert [hit["path"] for hit in hits] == ["a.md"]
    gone = _set(client, changed, status=None).json()["content"]
    assert "status" not in gone
    assert ("z: 1" in content) == ("z: 1" in gone)
    assert gone.rstrip().endswith(("text", "no frontmatter"))


@pytest.mark.parametrize(
    ("old", "changes", "new"),
    [
        # A list goes, the comments around it stay.
        ("# x\na:\n  - 1\n  - 2  # two\n# y\nz: 1\n", {"a": None}, "# x\n# y\nz: 1\n"),
        ("a: [1,\n  2] # l\nz: 1 # one\n", {"a": "n"}, "a: n # l\nz: 1 # one\n"),
        ("a:\n  - 1\n  - 2\n# y\nz: 1\n", {"a": 5}, "a: 5\n# y\nz: 1\n"),
        ("a:\n- b: 1\n  c: 2\nz: 1\n", {"a": None}, "z: 1\n"),
        ("a: |\n  t\n  u\nz: 1\n", {"a": "v"}, "a: v\nz: 1\n"),
        ("a: >-\n  t\n  u\nz: 1\n", {"a": None}, "z: 1\n"),
        # Text YAML would read as something else.
        ("z: 1 # one\n", {"on": "off"}, "z: 1 # one\n'on': 'off'\n"),
        ("z: 1 # one\n", {"2026": "x"}, "z: 1 # one\n'2026': x\n"),
        ("z: 1 # one\n", {"a": "x\ny"}, 'z: 1 # one\na: "x\\ny"\n'),
        ("z: 1 # one\n", {"a": "2026-W52-5"}, "z: 1 # one\na: 2026-W52-5\n"),
        # The key as given wins over one with other capitals.
        ("a: 1 # x\nA: 2\n", {"a": 3}, "a: 3 # x\nA: 2\n"),
        # These can't be changed alone, and still lose no value.
        ("a: &v x\nb: *v\n", {"b": "y"}, "a: x\nb: y\n"),
        ("a: 1\na: 2\nz: 1\n", {"a": 3}, "a: 3\nz: 1\n"),
    ],
)
def test_a_change_touches_nothing_else(
    client: TestClient, vault: Path, old: str, changes: dict[str, object], new: str
) -> None:
    # The first line's indentation makes it a code block.
    text = "\n    code\n\ntext  \n\n"
    stamps = "created: 2026-01-01\nupdated: 2026-01-01\n"
    (vault / "a.md").write_text(f"---\n{stamps}{old}---\n{text}", encoding="utf-8")
    note = client.get("/api/notes/a.md").json()
    answer = _set(client, note, **changes)
    assert answer.status_code == 200, answer.text
    content = answer.json()["content"]
    assert content.startswith("---\ncreated: 2026-01-01\nupdated: ")
    assert content.split("\n", 3)[3] == f"{new}---\n{text}"


def test_of_two_with_one_version_one_gets_through(client: TestClient) -> None:
    note = _put(client, "a.md", "---\nstatus: open\n---\n")
    with ThreadPoolExecutor(4) as pool:
        answers = list(
            pool.map(lambda n: _set(client, note, assignee=f"p{n}"), range(4))
        )
    assert sorted(answer.status_code for answer in answers) == [200, 412, 412, 412]
    [won] = [n for n, answer in enumerate(answers) if answer.status_code == 200]
    assert f"assignee: p{won}" in client.get("/api/notes/a.md").json()["content"]


def test_what_is_refused(client: TestClient) -> None:
    note = _put(client, "a.md", "text")
    assert _set(client, note, updated="2020-01-01").status_code == 422
    assert _set(client, note).status_code == 422
    assert _set(client, note, **{"created ": "2020-01-01"}).status_code == 422
    assert _set(client, note, status=["a"]).status_code == 422
    assert _set(client, note, **{"a\nb": "x"}).status_code == 422
    assert _set(client, {"path": "no.md", "version": "x"}, a="b").status_code == 404
    assert client.get("/api/notes/a.md").json()["version"] == note["version"]


def _lists(client: TestClient) -> tuple[list[str], list[str]]:
    answer = client.get("/api/reviews").json()
    for name in ("due", "stale"):
        assert answer[name]["total"] == len(answer[name]["notes"])
    due, stale = (
        [note["path"] for note in answer[name]["notes"]] for name in ("due", "stale")
    )
    # The same notes are due when asked one by one.
    app = cast(FastAPI, client.app)
    vault = app.state.vaults["default"]
    paths = [note.path for note in list_notes(vault.index)]
    assert sorted(review_due(app.state.auth_db, vault, paths)) == sorted(due + stale)
    return due, stale


def test_the_lists_follow_the_review_period(client: TestClient) -> None:
    for path, frontmatter in {
        "never.md": "",
        "ten.md": f"reviewed: {_day(10)}",
        "forty.md": f"reviewed: {_day(40)}",
        "by.md": f"review_by: {_day(1)}",
        # Not tomorrow, which comes when this runs at midnight.
        "later.md": f"review_by: {_day(-9)}",
        "again.md": f"review_by: {_day(20)}\nreviewed: {_day(5)}",
        "old.md": f"reviewed: {_day(90)}\nsuperseded_by: new.md",
    }.items():
        _put(client, path, f"---\n{frontmatter}\n---\n")
    assert _lists(client) == (["by.md"], [])

    def period(days: int | None) -> None:
        answer = client.put(
            "/api/vaults/default/review-period", json={"review_period_days": days}
        )
        assert answer.status_code == 200, answer.text

    period(30)
    assert _lists(client)[0] == ["forty.md", "by.md"]
    period(7)
    assert _lists(client)[0] == ["forty.md", "ten.md", "by.md"]

    note = client.get("/api/notes/forty.md").json()
    assert _set(client, note, reviewed=TODAY.isoformat()).status_code == 200
    assert _lists(client)[0] == ["ten.md", "by.md"]
    # A period longer than there are days.
    period(10**9)
    assert _lists(client) == (["by.md"], [])


def test_stale_notes_go_by_their_own_date_and_then_the_file_s(
    client: TestClient, vault: Path
) -> None:
    old = (datetime.now(UTC) - timedelta(days=100)).timestamp()
    for path, text in {
        "file.md": "text",
        "said.md": f"---\nupdated: {_day(200)}\n---\n",
        "fresh.md": f"---\nupdated: {_day(2)}\n---\n",
        "asked.md": f"---\nreview_by: {_day(-9)}\n---\n",
        "daily/2020-01-01.md": "text",
        "templates/plan.md": "text",
        "daily-plans/x.md": "text",
    }.items():
        (vault / path).parent.mkdir(exist_ok=True)
        (vault / path).write_text(text, encoding="utf-8")
        os.utime(vault / path, (old, old))
    app = cast(FastAPI, client.app)
    rebuild_index(app.state.vaults["default"].index, vault)
    client.put("/api/vaults/default/review-period", json={"review_period_days": 60})
    assert _lists(client) == ([], ["said.md", "daily-plans/x.md", "file.md"])
    answer = client.get("/api/reviews", params={"limit": 1}).json()["stale"]
    assert (answer["total"], len(answer["notes"])) == (3, 1)


def test_a_found_note_says_since_when_it_is_due(client: TestClient) -> None:
    _put(client, "due.md", f"---\nreview_by: {_day(3)}\n---\nzebra")
    _put(client, "read.md", f"---\nreviewed: {_day(40)}\n---\nzebra")
    _put(client, "fresh.md", "zebra")

    def recalled() -> dict[str, str | None]:
        answer = client.post("/api/recall", json={"prompt": "zebra"})
        assert answer.status_code == 200, answer.text
        return {note["path"]: note["review_due"] for note in answer.json()["notes"]}

    assert recalled() == {"due.md": _day(3), "read.md": None, "fresh.md": None}
    client.put("/api/vaults/default/review-period", json={"review_period_days": 30})
    assert recalled() == {"due.md": _day(3), "read.md": _day(10), "fresh.md": None}

    token = client.headers["Authorization"].removeprefix("Bearer ")
    answer = call_tool_over_http(client, token, "search-notes", {"query": "zebra"})
    hits = answer["structuredContent"]["result"]
    # Only the notes that are due spend an agent's tokens on it.
    assert {hit["path"]: hit.get("review_due") for hit in hits} == recalled()
    assert ["review_due" in hit for hit in hits].count(True) == 2


def test_a_period_read_during_a_change_is_not_kept(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = cast(FastAPI, client.app)
    auth_db = get_auth_db(app)
    key = rule_key(app.state.vaults["default"].config)
    read = vault_policy.get_vault_policy

    def changed_meanwhile(*args: Any) -> vault_policy.VaultPolicy:
        policy = read(*args)
        monkeypatch.setattr(vault_policy, "get_vault_policy", read)
        vault_policy.set_review_period(auth_db, key, 30)
        return policy

    auth_db.forget_review_periods()
    monkeypatch.setattr(vault_policy, "get_vault_policy", changed_meanwhile)
    assert vault_policy.lately_read_review_period(auth_db, key) is None
    assert vault_policy.lately_read_review_period(auth_db, key) == 30
