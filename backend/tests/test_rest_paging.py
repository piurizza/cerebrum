"""The list routes answer a page at a time when asked, and whole when not."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.index.indexer import remove_note
from cerebrum.index.paging import encode_cursor
from tests.test_mcp_bounds import _insert_links, _insert_notes


@pytest.fixture
def client(authenticated_client: TestClient) -> TestClient:
    return authenticated_client


def _index(client: TestClient) -> Any:
    state = client.app.state  # type: ignore[attr-defined]
    return state.vaults[state.default_vault].index


def _walk(client: TestClient, url: str, params: dict[str, Any]) -> list[list[Any]]:
    """Every page of `url`, following the header until it is left out."""
    pages: list[list[Any]] = []
    cursor: str | None = None
    while True:
        more = {} if cursor is None else {"cursor": cursor}
        response = client.get(url, params=params | more)
        assert response.status_code == 200, response.text
        pages.append(response.json())
        cursor = response.headers.get("X-Next-Cursor")
        if cursor is None:
            return pages


def _put(client: TestClient, path: str, content: str) -> None:
    assert client.put(f"/api/notes/{path}", content=content).status_code == 200


def _put_tasks(client: TestClient) -> None:
    _put(
        client,
        "a.md",
        "---\ntags: [work]\n---\n- [ ] A1\n- [ ] A2\n- [x] Old ✅ 2026-12-01\n"
        "- [x] New ✅ 2026-12-03\n",
    )
    _put(
        client,
        "b.md",
        "---\ntags: [work]\n---\n- [ ] B1\n- [x] Mid ✅ 2026-12-02\n"
        "- [x] Also new ✅ 2026-12-03\n",
    )
    _put(client, "c.md", "---\ntags: [work]\n---\nSee [A](a.md)\n")
    _put(client, "d.md", "See [A](a.md) and [[a]]\n")


@pytest.mark.parametrize(
    ("url", "params", "count"),
    [
        ("/api/notes", {}, 4),
        ("/api/notes/a.md/backlinks", {}, 2),
        ("/api/tasks", {}, 3),
        ("/api/tasks/done", {"since": "2026-12-01"}, 4),
        ("/api/search", {"q": "#work"}, 3),
    ],
)
def test_the_pages_of_a_list_are_the_whole_list(
    client: TestClient, url: str, params: dict[str, Any], count: int
) -> None:
    _put_tasks(client)
    whole = client.get(url, params=params)

    assert len(whole.json()) == count
    assert "X-Next-Cursor" not in whole.headers
    for limit in (1, 2, count):
        pages = _walk(client, url, params | {"limit": limit})
        assert [item for page in pages for item in page] == whole.json()
        assert len(pages) == -(-count // limit)
    # A cursor without a limit gives the rest.
    first = client.get(url, params=params | {"limit": 1})
    rest = client.get(url, params=params | {"cursor": first.headers["X-Next-Cursor"]})
    assert first.json() + rest.json() == whole.json()


def test_a_page_of_done_tasks_goes_on_after_a_task_is_ticked(
    client: TestClient,
) -> None:
    _put_tasks(client)
    params = {"since": "2026-12-01", "limit": 2}
    first = client.get("/api/tasks/done", params=params)

    _put(client, "0.md", "- [x] Newest ✅ 2026-12-04\n")
    after = client.get(
        "/api/tasks/done", params=params | {"cursor": first.headers["X-Next-Cursor"]}
    )

    assert [task["text"] for task in first.json()] == ["New", "Also new"]
    assert [task["text"] for task in after.json()] == ["Mid", "Old"]


def test_notes_can_be_narrowed_and_a_cursor_outlives_its_note(
    client: TestClient,
) -> None:
    index = _index(client)
    _insert_notes(index, ["a/1.md", "a/2.md", "a/3.md", "b.md"], 1_000)
    _insert_notes(index, ["a/new.md"], 2_000)

    first = client.get("/api/notes", params={"folder": "a", "limit": 2})
    remove_note(index, "a/2.md")
    second = client.get(
        "/api/notes",
        params={"folder": "a", "limit": 2, "cursor": first.headers["X-Next-Cursor"]},
    )
    changed = client.get("/api/notes", params={"changed_since": "1970-01-01T00:33:20Z"})

    assert [note["path"] for note in second.json()] == ["a/3.md", "a/new.md"]
    assert "X-Next-Cursor" not in second.headers
    assert [note["path"] for note in changed.json()] == ["a/new.md"]


@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("/api/notes", {"limit": 0}),
        ("/api/notes", {"limit": 501}),
        ("/api/notes", {"cursor": "nonsense"}),
        ("/api/notes/a.md/backlinks", {"cursor": "nonsense"}),
        ("/api/tasks", {"cursor": "nonsense"}),
        ("/api/notes", {"cursor": encode_cursor("note", "\ud800")}),
        ("/api/tasks", {"cursor": encode_cursor("task", "a.md", "1")}),
        ("/api/tasks/done", {"since": "2026-12-01", "cursor": "nonsense"}),
        ("/api/search", {"q": "#work", "cursor": "nonsense"}),
        ("/api/search", {"q": "words", "cursor": "nonsense"}),
        ("/api/graph", {"depth": 2}),
        ("/api/graph", {"path": "a.md", "depth": 4}),
    ],
)
def test_a_bad_page_is_refused(
    client: TestClient, url: str, params: dict[str, Any]
) -> None:
    assert client.get(url, params=params).status_code == 422


def test_a_cursor_of_another_list_is_refused(client: TestClient) -> None:
    _put_tasks(client)
    cursor = client.get("/api/tasks", params={"limit": 1}).headers["X-Next-Cursor"]

    response = client.get("/api/notes", params={"cursor": cursor})

    assert response.status_code == 422
    assert "start again" in response.json()["detail"]


def test_a_word_search_takes_a_limit(client: TestClient) -> None:
    for name in ("a", "b", "c"):
        _put(client, f"{name}.md", "keyword\n")

    response = client.get("/api/search", params={"q": "keyword", "limit": 2})

    assert len(response.json()) == 2
    assert "X-Next-Cursor" not in response.headers


def test_the_graph_around_a_note(client: TestClient) -> None:
    leaves = [f"leaf-{i:03}.md" for i in range(250)]
    index = _index(client)
    _insert_notes(index, ["hub.md", *leaves])
    _insert_links(index, [(leaf, "hub.md") for leaf in leaves])

    whole = client.get("/api/graph").json()
    leaf = client.get("/api/graph", params={"path": leaves[0]}).json()
    hub = client.get("/api/graph", params={"path": "hub.md", "depth": 2}).json()

    assert len(whole["nodes"]) == 251
    assert whole["truncated"] is None
    assert [node["path"] for node in leaf["nodes"]] == [leaves[0], "hub.md"]
    assert leaf["truncated"] is None
    assert len(hub["nodes"]) == 200
    assert "200 of 251" in hub["truncated"]
    assert client.get("/api/graph", params={"path": "no.md"}).status_code == 404


def test_the_graph_around_a_note_with_many_links_says_what_can_be_done(
    client: TestClient,
) -> None:
    paths = [f"n-{i:03}.md" for i in range(250)]
    index = _index(client)
    _insert_notes(index, ["index.md", *paths])
    _insert_links(index, [("index.md", path) for path in paths])

    graph = client.get("/api/graph", params={"path": "index.md"}).json()

    assert len(graph["nodes"]) == 200
    assert "own links by reading it" in graph["truncated"]
    assert "depth" not in graph["truncated"]


def test_another_origin_may_read_the_cursor(client: TestClient) -> None:
    response = client.get("/api/notes", headers={"Origin": "http://localhost:5173"})

    exposed = response.headers["access-control-expose-headers"].split(", ")
    assert "X-Next-Cursor" in exposed
    assert "X-Search-Mode" in exposed
