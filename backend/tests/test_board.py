"""The board: notes as cards, a column for each status."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.index import board
from tests.test_vault_owner_access import _person, _rule, admin, extra_vaults

__all__ = ["admin", "extra_vaults"]


@pytest.fixture(name="client")
def client_fixture(authenticated_client: TestClient) -> TestClient:
    return authenticated_client


def _put(client: TestClient, path: str, head: str, body: str = "") -> dict[str, Any]:
    answer = client.put(f"/api/notes/{path}", content=f"---\n{head}\n---\n{body}")
    assert answer.status_code == 200, answer.text
    note: dict[str, Any] = answer.json()
    return note


def _board(client: TestClient, **params: str | int) -> dict[str, Any]:
    answer = client.get("/api/board", params=params)
    assert answer.status_code == 200, answer.text
    shown: dict[str, Any] = answer.json()
    return shown


def _columns(shown: dict[str, Any]) -> dict[str | None, list[str]]:
    return {
        column["value"]: [card["path"] for card in column["cards"]]
        for column in shown["columns"]
    }


def test_a_new_vault_has_an_empty_board(client: TestClient) -> None:
    _put(client, "a.md", "title: type task", "type:task")
    shown = _board(client)
    assert _columns(shown) == {"todo": [], "doing": [], "done": []}
    assert shown["card_properties"] == {"type": "task"}
    assert shown["you"] == "mcp-test-user"
    assert not shown["boards"]


def test_task_notes_are_in_the_column_of_their_status(client: TestClient) -> None:
    _put(client, "late.md", "type: task\nstatus: Todo")
    _put(
        client,
        "soon.md",
        "type: task\nstatus: todo\ndue: 2027-01-02\nassignee: ann\npriority: 1"
        "\nblocked_by: [a.md, b.md]",
    )
    _put(client, "stuck.md", "type: task\nstatus: Waiting for Bo")
    _put(client, "new.md", "type: task")
    _put(client, "templates/task.md", "type: task\nstatus: todo")
    _put(client, "other.md", "status: todo")
    shown = _board(client)
    # The order: without a status, the usual ones, then the others.
    assert list(_columns(shown).items()) == [
        (None, ["new.md"]),
        ("todo", ["soon.md", "late.md"]),
        ("doing", []),
        ("done", []),
        ("Waiting for Bo", ["stuck.md"]),
    ]
    soon = shown["columns"][1]["cards"][0]
    version = soon.pop("version")
    assert version == client.get("/api/notes/soon.md").json()["version"]
    assert soon == {
        "path": "soon.md",
        "title": "soon",
        "assignee": "ann",
        "due": "2027-01-02",
        "priority": "1",
        "blocked_by": ["a.md", "b.md"],
        "can_move": True,
    }
    first = _board(client, limit=1)["columns"][1]
    assert (first["total"], len(first["cards"])) == (2, 1)


def test_of_two_people_moving_one_card_one_is_told(client: TestClient) -> None:
    _put(client, "a.md", "type: task\nstatus: todo")
    card = _board(client)["columns"][0]["cards"][0]

    def move(status: str) -> int:
        return client.patch(
            "/api/notes/a.md/properties",
            json={"set": {"status": status}, "base_version": card["version"]},
        ).status_code

    assert (move("doing"), move("done")) == (200, 412)
    assert _columns(_board(client))["doing"] == ["a.md"]


def test_a_save_between_the_reads_gives_no_version(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put(client, "a.md", "type: task\nstatus: todo")
    read = board._read  # pylint: disable=protected-access

    def then_ann_takes_it(*args: Any) -> Any:
        found = read(*args)
        _put(client, "a.md", "type: task\nstatus: todo\nassignee: ann")
        return found

    monkeypatch.setattr(board, "_read", then_ann_takes_it)
    card = _board(client)["columns"][0]["cards"][0]
    assert (card["assignee"], card["version"]) == (None, "")


def test_a_card_with_several_values_is_not_moved(client: TestClient) -> None:
    _put(client, "a.md", "type: task\nstatus: [todo, late]")
    assert _board(client)["columns"][0]["cards"][0]["can_move"] is False


def test_too_many_values_get_no_column(client: TestClient) -> None:
    _put(client, "b.md", "type: board\ngroup_by: Title")
    for number in range(53):
        _put(client, f"n{number}.md", f"type: task\ntitle: t{number:02}")
    shown = _board(client, path="b.md")
    assert (len(shown["columns"]), shown["hidden_columns"]) == (50, 3)


def test_a_board_note_is_read_as_a_search_reads_it(client: TestClient) -> None:
    _put(client, "templates/b.md", "type: board")
    _put(
        client,
        "b.md",
        "Type: Board\nQuery: type:job\ncolumns: [yes, 2027-01-02, ' x ']",
    )
    _put(client, "a.md", "type: job\nstatus: yes")
    shown = _board(client, path="b.md")
    assert _columns(shown) == {"true": ["a.md"], "2027-01-02": [], "x": []}
    assert [one["path"] for one in shown["boards"]] == ["b.md"]


def test_a_card_whose_file_changed_since_has_no_version(client: TestClient) -> None:
    _put(client, "a.md", "type: task\nstatus: todo")
    runtimes = cast(FastAPI, client.app).state.vaults
    file = runtimes["default"].config.root / "a.md"
    windows = file.read_bytes().replace(b"\n", b"\r\n")
    file.write_bytes(windows)
    # Other line endings are the same text, and the version is the file's.
    card = _board(client)["columns"][0]["cards"][0]
    assert card["version"] == client.get("/api/notes/a.md").json()["version"]
    file.write_bytes(windows.replace(b"todo", b"done"))
    assert _board(client)["columns"][0]["cards"][0]["version"] == ""


def test_a_note_describes_a_board(client: TestClient) -> None:
    _put(
        client,
        "boards/web.md",
        'title: Web\ntype: board\nquery: "#work type:task project:web -hidden:*"\n'
        "group_by: stage\ncolumns: [1, Live]",
    )
    assert _columns(_board(client, path="boards/web.md")) == {"1": [], "Live": []}
    _put(client, "a.md", "type: task\nproject: web\nstage: 1\ntags: [work]")
    _put(client, "b.md", "type: task\nproject: app\nstage: 1\ntags: [work]")
    _put(client, "c.md", "type: task\nproject: web\nstage: 1")
    shown = _board(client, path="boards/web.md")
    assert _columns(shown) == {"1": ["a.md"], "Live": []}
    assert shown["title"] == "Web"
    assert shown["card_properties"] == {"type": "task", "project": "web"}
    assert shown["card_tags"] == ["work"]
    assert shown["boards"] == [{"path": "boards/web.md", "title": "Web"}]


@pytest.mark.parametrize(
    ("head", "status", "says"),
    [
        ("title: a", 422, "no `type: board`"),
        ("type: board\ncolumns: todo", 422, "`columns`"),
        ("type: board\nquery: [a]", 422, "`query`"),
        ("type: board\ngroup_by: updated", 422, "every save"),
        ("type: board\ngroup_by: Tags", 422, "tags"),
    ],
)
def test_a_note_that_describes_no_board_says_why(
    client: TestClient, head: str, status: int, says: str
) -> None:
    _put(client, "a.md", head)
    answer = client.get("/api/board", params={"path": "a.md"})
    assert answer.status_code == status
    assert says in answer.json()["detail"]
    assert client.get("/api/board", params={"path": "no.md"}).status_code == 404
    assert client.get("/api/board", params={"path": "../x.md"}).status_code == 400


def test_a_deleted_board_is_not_for_a_reader(admin: TestClient) -> None:
    admin.put("/api/v/hr/notes/plan.md", content="---\ntype: board\n---\n")
    admin.delete("/api/v/hr/notes/plan.md")
    (deleted,) = admin.get("/api/v/hr/trash").json()["notes"]
    found = {}
    for role in ("read", "write"):
        person = _person(admin, role)
        _rule(admin, person.id, "hr", role)
        found[role] = admin.get(
            "/api/v/hr/board",
            params={"path": deleted["path"]},
            headers=person.session,
        ).status_code
    assert found == {"read": 403, "write": 200}


def test_many_boards_at_once_are_all_answered(client: TestClient) -> None:
    def ask(number: int) -> int:
        path = "/api/board" if number % 2 else "/api/tokens"
        return client.get(path).status_code

    with ThreadPoolExecutor(6) as pool:
        assert set(pool.map(ask, range(400))) == {200}
