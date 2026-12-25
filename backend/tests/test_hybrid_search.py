"""Hybrid search: keyword and meaning fused into one list (U5; R1, R3, R4;
KTD6, KTD7; AE1, AE2, AE3).

A fake OpenAI-style endpoint gives each text a vector by topic words, so a
query and a note that share a topic but no words are near each other, as a
real model makes a paraphrase or a translation. Vectors are made by the
real embedding worker, one pass at a time.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum.index.db import search_notes
from cerebrum.index.indexer import PendingRenameCache, rebuild_index
from cerebrum.main import create_app
from cerebrum.mcp.server import create_mcp_server
from cerebrum.notes.service import write_note
from cerebrum.search import embeddings, hybrid
from cerebrum.search.worker import EmbeddingWorker
from cerebrum.settings import Settings, get_settings
from cerebrum.vaults import VaultRuntime
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    call_tool_over_http,
    issue_test_access_token,
    set_test_app_env,
    wait_for_indexing,
)
from tests.test_embeddings import (  # noqa: F401  # pylint: disable=unused-import
    FakeEndpoint,
    _embeddings_env,
    _enable,
)
from tests.test_vault_routes import vault_config

# Words that put a text on one axis; the last axis is shared by every text,
# so none has a zero vector.
_TOPICS = (
    ("deploy", "release", "rilascio", "fallito", "fails", "crash"),
    ("garden", "orto", "pomodori", "tomatoes", "basilico"),
    ("budget", "spending", "spesa", "costs"),
    ("sleep", "sonno", "bedtime"),
)


class TopicEndpoint(FakeEndpoint):
    def __init__(self) -> None:
        super().__init__(dimension=len(_TOPICS) + 1)
        self.fail = False

    def vector_for(self, text: str) -> list[float]:
        lowered = text.lower()
        vector = [
            1.0 if any(word in lowered for word in words) else 0.0 for words in _TOPICS
        ]
        return [*vector, 0.1]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.fail:
            self.requests.append(request)
            return httpx2.Response(503)
        return super().__call__(request)

    @property
    def query_requests(self) -> int:
        return sum(
            1
            for body in self.bodies
            if any(str(text).startswith("query: ") for text in body["input"])  # type: ignore[attr-defined]
        )


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> TopicEndpoint:
    fake = TopicEndpoint()
    embeddings.use_transport(httpx2.MockTransport(fake))
    _enable(monkeypatch)
    return fake


def _note(title: str, body: str, tags: str = "") -> str:
    tag_line = f"tags: [{tags}]\n" if tags else ""
    return f"---\ntitle: {title}\n{tag_line}---\n{body}\n"


_NOTES = {
    "rilascio.md": _note(
        "Rilascio fallito in produzione", "La versione 2.3 è andata in crash."
    ),
    "flaky.md": _note(
        "Flaky checks", "A check that may fail at random is quarantined."
    ),
    "orto.md": _note("Orto sul balcone", "Pomodori e basilico in vaso.", "casa"),
    "budget.md": _note("Quarterly budget", "Spending plan for the quarter.", "finance"),
    "budget-notes.md": _note(
        "Budget meeting", "Notes from the budget review.", "meetings"
    ),
    "sleep.md": _note("Sleep habits", "Same bedtime every night."),
}


def _write(vault: Path, notes: dict[str, str]) -> None:
    for path, text in notes.items():
        write_note(vault, path, text)


def _embed_all(db: sqlite3.Connection, vault: Path) -> None:
    config = vault_config("default", is_default=True)
    runtime = VaultRuntime(
        config=config.__class__(**{**config.__dict__, "root": vault}),
        conn=db,
        pending_renames=PendingRenameCache(30),
    )
    worker = EmbeddingWorker()
    worker.register(runtime)
    while worker.run_once():
        pass
    assert not worker.backoff_seconds


@pytest.fixture
def indexed(
    vault: Path, db: sqlite3.Connection, endpoint: TopicEndpoint
) -> sqlite3.Connection:
    del endpoint
    _write(vault, _NOTES)
    rebuild_index(db, vault)
    _embed_all(db, vault)
    return db


def _paths(db: sqlite3.Connection, query: str, limit: int | None = 10) -> list[str]:
    return [hit.path for hit in hybrid.search(db, query, limit=limit)]


# --- found by meaning ----------------------------------------------------


def test_ae1_a_paraphrase_finds_the_note_sharing_none_of_its_words(
    indexed: sqlite3.Connection,
) -> None:
    """AE1: "deploy fails" shares no word with the Italian note, while the
    keyword search alone ranks the note that has "fail" in it first."""
    assert [hit.path for hit in search_notes(indexed, "deploy fails")] == ["flaky.md"]

    assert _paths(indexed, "deploy fails")[0] == "rilascio.md"


def test_ae2_an_exact_title_match_stays_first(indexed: sqlite3.Connection) -> None:
    assert _paths(indexed, "quarterly budget")[0] == "budget.md"
    assert _paths(indexed, "Orto sul balcone")[0] == "orto.md"


def test_a_note_matching_some_of_the_words_is_still_returned(
    indexed: sqlite3.Connection,
) -> None:
    """R4: every note keyword search finds is in the hybrid answer."""
    keyword = {hit.path for hit in search_notes(indexed, "budget review sleep", 200)}

    assert keyword <= set(_paths(indexed, "budget review sleep", 200))


def test_a_note_without_a_vector_yet_is_found_by_keyword(
    vault: Path, indexed: sqlite3.Connection
) -> None:
    """A note saved after the worker's last pass has no vector; keyword
    search still finds it."""
    write_note(vault, "fresh.md", _note("Fresh", "zucchine appena raccolte"))
    rebuild_index(indexed, vault)

    assert "fresh.md" in _paths(indexed, "zucchine")


def test_no_vectors_at_all_returns_the_keyword_order(
    vault: Path, db: sqlite3.Connection, endpoint: TopicEndpoint
) -> None:
    del endpoint
    _write(vault, _NOTES)
    rebuild_index(db, vault)

    assert _paths(db, "budget") == [hit.path for hit in search_notes(db, "budget", 10)]


def test_notes_far_from_the_nearest_are_left_out(
    indexed: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The vector search always has nearest notes; only those within
    `MEANING_BAND` of the nearest are kept, so a query about releases does
    not bring the garden, the budget and the sleep notes along."""
    # "release" is in no note: every hit is by meaning.
    assert not search_notes(indexed, "release")
    assert _paths(indexed, "release") == ["rilascio.md"]

    monkeypatch.setattr(hybrid, "MEANING_BAND", 2.0)
    assert set(_paths(indexed, "release")) == set(_NOTES)


# --- tags and caps -----------------------------------------------------------


def test_a_tag_filter_applies_to_the_notes_found_by_meaning(
    indexed: sqlite3.Connection,
) -> None:
    assert _paths(indexed, "deploy fails #casa") == []
    assert _paths(indexed, "tomatoes #casa") == ["orto.md"]
    assert "orto.md" not in _paths(indexed, "tomatoes -#casa")


def test_the_limit_caps_the_fused_list(indexed: sqlite3.Connection) -> None:
    assert len(_paths(indexed, "budget sleep garden", limit=2)) == 2


def test_a_query_of_only_tags_lists_as_before(indexed: sqlite3.Connection) -> None:
    assert _paths(indexed, "#finance") == ["budget.md"]


# --- meaning unavailable: the keyword search, unchanged (R3) ---------------


@pytest.mark.parametrize(
    "query", ["quarterly budget", "deploy fails", "budget -#meetings", "a", ""]
)
def test_ae3_without_an_endpoint_the_answer_is_the_keyword_search(
    vault: Path, db: sqlite3.Connection, query: str
) -> None:
    _write(vault, _NOTES)
    rebuild_index(db, vault)
    calls: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(500)

    embeddings.use_transport(httpx2.MockTransport(record))

    assert hybrid.search(db, query, limit=10) == search_notes(db, query, limit=10)
    assert not calls


def test_a_one_character_query_embeds_nothing(
    indexed: sqlite3.Connection, endpoint: TopicEndpoint
) -> None:
    before = endpoint.query_requests

    assert _paths(indexed, "q") == [hit.path for hit in search_notes(indexed, "q", 10)]
    assert endpoint.query_requests == before


def test_an_endpoint_down_gives_keyword_results_and_is_not_asked_again_at_once(
    indexed: sqlite3.Connection, endpoint: TopicEndpoint
) -> None:
    endpoint.fail = True
    sent = len(endpoint.requests)

    assert _paths(indexed, "deploy fails") == ["flaky.md"]
    assert _paths(indexed, "garden") == [
        hit.path for hit in search_notes(indexed, "garden", 10)
    ]
    # One request failed; the second search did not wait for another.
    assert len(endpoint.requests) == sent + 1


def test_the_endpoint_is_asked_again_after_the_retry_interval(
    indexed: sqlite3.Connection,
    endpoint: TopicEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_000.0]
    monkeypatch.setattr(embeddings, "_clock", lambda: now[0])
    endpoint.fail = True
    _paths(indexed, "deploy fails")
    endpoint.fail = False

    now[0] += embeddings.QUERY_RETRY_SECONDS + 1
    assert _paths(indexed, "deploy fails")[0] == "rilascio.md"


def test_a_repeated_query_is_embedded_once(
    indexed: sqlite3.Connection, endpoint: TopicEndpoint
) -> None:
    before = endpoint.query_requests
    first = _paths(indexed, "deploy fails")

    assert _paths(indexed, "deploy fails") == first
    assert endpoint.query_requests == before + 1


def test_a_search_waits_at_most_the_query_timeout(
    indexed: sqlite3.Connection,
    endpoint: TopicEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker's long timeout is for background work; a search caps it."""
    del endpoint
    timeouts: list[object] = []
    real_client = httpx2.Client

    def recording_client(*args: object, **kwargs: object) -> httpx2.Client:
        timeouts.append(kwargs.get("timeout"))
        return real_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(embeddings.httpx2, "Client", recording_client)
    _paths(indexed, "a new query about tomatoes")

    assert timeouts == [embeddings.QUERY_TIMEOUT_SECONDS]


# --- REST and MCP serve it (KTD7) -----------------------------------------


@pytest.fixture
def semantic_client(
    endpoint: TopicEndpoint, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    del endpoint
    yield from _semantic_app(vault, monkeypatch)


def _semantic_app(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    _write(vault, _NOTES)
    set_test_app_env(vault, monkeypatch)
    with TestClient(create_app()) as client:
        wait_for_indexing(client)
        worker = client.app.state.embedding_worker  # type: ignore[attr-defined]
        assert worker is not None and worker.wait_idle()
        yield client
    get_settings.cache_clear()


def test_rest_search_finds_by_meaning(semantic_client: TestClient) -> None:
    token = issue_test_access_token(semantic_client)
    found = semantic_client.get(
        "/api/search",
        params={"q": "deploy fails"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert found.status_code == 200
    assert found.json()[0]["path"] == "rilascio.md"


def test_mcp_search_finds_by_meaning_with_the_same_hit_shape(
    semantic_client: TestClient,
) -> None:
    token = issue_test_access_token(semantic_client)
    result = call_tool_over_http(
        semantic_client, token, "search-notes", {"query": "deploy fails"}
    )

    hits = result["structuredContent"]["result"]
    assert hits[0]["path"] == "rilascio.md"
    assert set(hits[0]) <= {"path", "title", "tags", "updated", "description"}


def _search_tool_description(client: TestClient) -> str:
    mcp = create_mcp_server(client.app)  # type: ignore[arg-type]

    async def read() -> str:
        async with Client(mcp) as mcp_client:
            tools = {tool.name: tool for tool in await mcp_client.list_tools()}
            return tools["search-notes"].description or ""

    return asyncio.run(read())


def test_an_agent_is_told_it_can_search_in_its_own_words(
    semantic_client: TestClient,
) -> None:
    token = issue_test_access_token(semantic_client)
    response = semantic_client.post(
        "/api/mcp",
        json=INITIALIZE_PAYLOAD,
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert "matches by meaning" in response.text
    assert "not a full sentence" not in response.text
    description = _search_tool_description(semantic_client)
    assert "another language" in description
    assert "closest notes come back" in description
    assert "No match returns an empty list" not in description


# --- agents keep keyword search (CEREBRUM_MCP_SEARCH_BY_MEANING) ----------


@pytest.fixture
def keyword_mcp_client(
    endpoint: TopicEndpoint, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    del endpoint
    monkeypatch.setenv("CEREBRUM_MCP_SEARCH_BY_MEANING", "false")
    yield from _semantic_app(vault, monkeypatch)


def test_with_mcp_meaning_off_rest_search_still_finds_by_meaning(
    keyword_mcp_client: TestClient,
) -> None:
    token = issue_test_access_token(keyword_mcp_client)
    found = keyword_mcp_client.get(
        "/api/search",
        params={"q": "deploy fails"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert found.status_code == 200
    assert found.json()[0]["path"] == "rilascio.md"


def test_with_mcp_meaning_off_the_agent_search_is_keyword_only(
    endpoint: TopicEndpoint, keyword_mcp_client: TestClient
) -> None:
    before = endpoint.query_requests
    token = issue_test_access_token(keyword_mcp_client)
    paraphrase = call_tool_over_http(
        keyword_mcp_client, token, "search-notes", {"query": "deploy fails"}
    )
    keyword = call_tool_over_http(
        keyword_mcp_client, token, "search-notes", {"query": "budget"}
    )

    assert endpoint.query_requests == before
    # The release note shares no word with the query: only meaning finds it.
    assert "rilascio.md" not in {
        hit["path"] for hit in paraphrase["structuredContent"]["result"]
    }
    assert {hit["path"] for hit in keyword["structuredContent"]["result"]} == {
        "budget.md",
        "budget-notes.md",
    }


def test_with_mcp_meaning_off_the_agent_is_told_to_use_keywords(
    keyword_mcp_client: TestClient,
) -> None:
    token = issue_test_access_token(keyword_mcp_client)
    response = keyword_mcp_client.post(
        "/api/mcp",
        json=INITIALIZE_PAYLOAD,
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )
    description = _search_tool_description(keyword_mcp_client)
    assert "not a full sentence" in response.text
    assert "matches by meaning" not in response.text
    assert "another language" not in description
    assert "No match returns an empty list" in description


def test_mcp_meaning_is_on_by_default_and_needs_an_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_settings.cache_clear()
    assert dict(Settings.model_fields)["cerebrum_mcp_search_by_meaning"].default
    assert get_settings().mcp_search_by_meaning is False  # no endpoint here
    _enable(monkeypatch)
    get_settings.cache_clear()
    assert get_settings().mcp_search_by_meaning is True
    monkeypatch.setenv("CEREBRUM_MCP_SEARCH_BY_MEANING", "false")
    get_settings.cache_clear()
    assert get_settings().mcp_search_by_meaning is False
    get_settings.cache_clear()


# --- words in quotes -----------------------------------------------------


def test_quoted_words_find_only_the_notes_that_hold_them(
    indexed: sqlite3.Connection,
) -> None:
    """Budget meeting is as near in meaning, without the words side by side."""
    assert set(_paths(indexed, "quarterly budget")) >= {"budget.md", "budget-notes.md"}

    assert _paths(indexed, '"quarterly budget"') == ["budget.md"]
    assert _paths(indexed, '"budget quarterly"') == []


def test_quoted_words_do_not_lift_the_limit(indexed: sqlite3.Connection) -> None:
    assert len(_paths(indexed, '"budget" note', limit=1)) == 1
