"""Word forms on `y`, and the second try of a search that found nothing."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from cerebrum.api.search import CORRECTED_HEADER
from cerebrum.index.index_file import IndexFile
from tests.index_support import index_sql


@pytest.fixture(name="client")
def client_fixture(authenticated_client: TestClient) -> TestClient:
    return authenticated_client


def _put(client: TestClient, path: str, text: str) -> None:
    assert client.put(f"/api/notes/{path}", content=text).is_success


def _search(client: TestClient, query: str) -> tuple[list[str], str | None]:
    answer = client.get("/api/search", params={"q": query})
    assert answer.status_code == 200, answer.text
    corrected = answer.headers.get(CORRECTED_HEADER)
    paths = sorted(hit["path"] for hit in answer.json())
    return paths, None if corrected is None else unquote(corrected)


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("deploy", ["a.md", "b.md"]),
        ("Deploying", ["a.md", "b.md"]),
        ("deployments", ["a.md", "b.md"]),
        ("pay", ["c.md", "d.md"]),
        ("payment", ["c.md"]),
        ("payments", ["c.md"]),
        ('"deploy"', ["a.md"]),
    ],
)
def test_words_on_y_find_their_other_forms(
    client: TestClient, query: str, found: list[str]
) -> None:
    _put(client, "a.md", "We deployed it")
    _put(client, "b.md", "The deployment")
    _put(client, "c.md", "They pay")
    _put(client, "d.md", "The payroll")
    assert _search(client, query) == (found, None)


@pytest.mark.parametrize(
    ("query", "found", "corrected"),
    [
        ("kuberntes", ["a.md"], "Kubernetes"),
        ("kubrenetes clutser", ["a.md"], "Kubernetes cluster"),
        ("kuberntes #ops", ["a.md"], "Kubernetes #ops"),
        ("kuberntes #home", [], None),
        ("stroy", ["b.md"], "story"),
        ("Müncehn", ["b.md"], "München"),
        # Found as it is.
        ("cluster", ["a.md"], None),
        ("cluster stroy", ["a.md"], None),
        # In quotes, too short, too far, or not a word.
        ('"kuberntes"', [], None),
        ("cta", [], None),
        ("elephant", [], None),
        ("clust3r", [], None),
    ],
)
def test_a_search_without_hits_tries_near_words(
    client: TestClient, query: str, found: list[str], corrected: str | None
) -> None:
    _put(client, "a.md", "---\ntags: [ops]\n---\nThe Kubernetes cluster")
    _put(client, "b.md", "A story of a cat in München")
    assert _search(client, query) == (found, corrected)


def test_the_text_around_the_near_word_is_shown(client: TestClient) -> None:
    _put(client, "a.md", "The Kubernetes cluster")
    (hit,) = client.get("/api/search?q=kuberntes").json()
    assert "Kubernetes" in hit["snippet"]


def test_vaults_correct_only_when_none_has_the_word(client: TestClient) -> None:
    name = client.get("/api/vaults").json()[0]["name"]
    _put(client, "a.md", "The Kubernetes cluster")

    def ask(query: str) -> Any:
        params = {"vault": name, "q": query}
        return client.get("/api/search-vaults", params=params).json()

    assert ask("cluster")["vaults"][0]["corrected"] is None
    near = ask("clutser")
    assert near["vaults"][0]["corrected"] == "cluster"
    assert "cluster" in near["hits"][0]["snippet"]


def test_the_list_of_words_leaves_the_index_as_it_is(client: TestClient) -> None:
    _put(client, "a.md", "one")
    conn: IndexFile = client.app.state.vaults[  # type: ignore[attr-defined]
        client.app.state.default_vault  # type: ignore[attr-defined]
    ].index
    _search(client, "ohter")
    names = {row[0] for row in index_sql(conn, "SELECT name FROM main.sqlite_master")}
    assert "note_words" not in names
