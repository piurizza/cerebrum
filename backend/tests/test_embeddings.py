"""The embeddings client and the distance engines.

The client talks to an OpenAI-compatible endpoint; every test here swaps in
`httpx2.MockTransport`, so nothing touches the network.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
from array import array
from collections.abc import Callable, Iterator

import httpx2
import pytest

from cerebrum.index import db
from cerebrum.index.db import connect_in_memory, distance_engine
from cerebrum.search import embeddings, vectors
from cerebrum.search.embeddings import EmbeddingsUnavailableError
from cerebrum.settings import get_settings

URL = "http://embedder.test:8000"
MODEL = "intfloat/multilingual-e5-small"

Handler = Callable[[httpx2.Request], httpx2.Response]


@pytest.fixture(autouse=True)
def _embeddings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every embeddings variable pinned to its default (blank is "default"
    for all but the prefixes), so a developer's shell or backend/.env never
    decides a test, and a fresh outage state for each."""
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", "")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_MODEL", "")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_API_KEY", "")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_QUERY_PREFIX", "query: ")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_PASSAGE_PREFIX", "passage: ")
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS", "20")
    get_settings.cache_clear()
    embeddings.reset_state()
    yield
    embeddings.use_transport(None)
    embeddings.reset_state()
    get_settings.cache_clear()


def _enable(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", URL)
    for key, value in env.items():
        monkeypatch.setenv(f"CEREBRUM_EMBEDDINGS_{key.upper()}", value)
    get_settings.cache_clear()


class FakeEndpoint:
    """An OpenAI-style embeddings server: records every request and answers
    each input with a vector derived from its text (so tests can tell which
    text produced which vector)."""

    def __init__(self, dimension: int = 4) -> None:
        self.dimension = dimension
        self.requests: list[httpx2.Request] = []
        self.bodies: list[dict[str, object]] = []
        self.handler: Handler | None = None

    def vector_for(self, text: str) -> list[float]:
        base = float(len(text) % 7 + 1)
        return [base * (i + 1) for i in range(self.dimension)]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.handler is not None:
            return self.handler(request)
        inputs = body["input"]
        data = [
            {"object": "embedding", "index": i, "embedding": self.vector_for(text)}
            for i, text in enumerate(inputs)
        ]
        return httpx2.Response(200, json={"object": "list", "data": data})


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> FakeEndpoint:
    fake = FakeEndpoint()
    embeddings.use_transport(httpx2.MockTransport(fake))
    _enable(monkeypatch)
    return fake


# --- semantic search off (AE3 at the client level) ------------------------


def test_unset_endpoint_makes_no_http_call(caplog: pytest.LogCaptureFixture) -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"data": []})

    embeddings.use_transport(httpx2.MockTransport(handler))
    assert embeddings.configured() is False
    with caplog.at_level(logging.DEBUG), pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_query("deploy fails")
    with pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_passages([("T", None, "body")])
    assert not calls
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_empty_batch_makes_no_call_even_when_configured(
    endpoint: FakeEndpoint,
) -> None:
    assert not embeddings.embed_passages([])
    assert not endpoint.requests


def test_blank_url_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", "   ")
    get_settings.cache_clear()
    assert embeddings.configured() is False


def test_the_url_must_be_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", "embedder:8000")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="CEREBRUM_EMBEDDINGS_URL"):
        get_settings()


# --- the request ----------------------------------------------------------


def test_a_query_is_prefixed_and_posted_to_v1_embeddings(
    endpoint: FakeEndpoint,
) -> None:
    vector = embeddings.embed_query("  deploy fails ")
    request = endpoint.requests[0]
    assert request.method == "POST"
    assert str(request.url) == f"{URL}/v1/embeddings"
    assert endpoint.bodies[0]["model"] == MODEL
    assert endpoint.bodies[0]["input"] == ["query: deploy fails"]
    assert "authorization" not in request.headers
    assert isinstance(vector, array) and len(vector) == 4


def test_a_trailing_slash_in_the_url_is_dropped(
    endpoint: FakeEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", URL + "/")
    get_settings.cache_clear()
    embeddings.embed_query("x")
    assert str(endpoint.requests[0].url) == f"{URL}/v1/embeddings"


def test_passages_carry_the_prefix_title_description_and_body(
    endpoint: FakeEndpoint,
) -> None:
    embeddings.embed_passages([("Deploy", "How we ship", "Body text here.")])
    assert endpoint.bodies[0]["input"] == [
        "passage: Deploy\nHow we ship\nBody text here."
    ]


def test_a_missing_description_is_skipped() -> None:
    assert embeddings.passage_text("Deploy", None, "Body") == "passage: Deploy\nBody"
    assert embeddings.passage_text("Deploy", "  ", "Body") == "passage: Deploy\nBody"


def test_a_long_note_is_cut_by_characters_keeping_title_first() -> None:
    text = embeddings.passage_text("Titolo", "Descrizione", "parola " * 50_000)
    assert text.startswith("passage: Titolo\nDescrizione\nparola")
    assert len(text) <= embeddings.MAX_PASSAGE_CHARS + len("passage: ")


def test_custom_prefixes_model_and_api_key(
    endpoint: FakeEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(
        monkeypatch,
        model="nomic-embed-text",
        query_prefix="search_query: ",
        passage_prefix="search_document: ",
        api_key=" sk-secret ",
    )
    embeddings.embed_query("ciao")
    embeddings.embed_passages([("T", None, "b")])
    assert endpoint.bodies[0]["model"] == "nomic-embed-text"
    assert endpoint.bodies[0]["input"] == ["search_query: ciao"]
    assert endpoint.bodies[1]["input"] == ["search_document: T\nb"]
    assert endpoint.requests[0].headers["authorization"] == "Bearer sk-secret"


def test_blank_prefixes_mean_no_prefix(
    endpoint: FakeEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(monkeypatch, query_prefix="", passage_prefix="")
    embeddings.embed_query("ciao")
    assert endpoint.bodies[0]["input"] == ["ciao"]


def test_passages_go_in_batches_and_keep_their_order(
    endpoint: FakeEndpoint,
) -> None:
    notes = [(f"Nota {i}", None, "x" * i) for i in range(20)]
    result = embeddings.embed_passages(notes)
    sizes = [len(body["input"]) for body in endpoint.bodies]  # type: ignore[arg-type]
    assert sizes == [8, 8, 4]
    assert max(sizes) == embeddings.BATCH_SIZE
    assert len(result) == 20
    # Each result is its own text's vector, normalised.
    for (title, description, body), vector in zip(notes, result, strict=True):
        text = embeddings.passage_text(title, description, body)
        expected = endpoint.vector_for(text)
        norm = math.sqrt(sum(v * v for v in expected))
        assert list(vector) == pytest.approx([v / norm for v in expected], abs=1e-6)


@pytest.mark.usefixtures("endpoint")
def test_vectors_are_unit_length_float32() -> None:
    vector = embeddings.embed_query("ciao")
    assert vector.typecode == "f"
    assert math.sqrt(sum(v * v for v in vector)) == pytest.approx(1.0, abs=1e-6)


def test_results_are_matched_by_index_when_the_server_reorders(
    endpoint: FakeEndpoint,
) -> None:
    def reordered(request: httpx2.Request) -> httpx2.Response:
        inputs = json.loads(request.content)["input"]
        data = [
            {"index": i, "embedding": endpoint.vector_for(text)}
            for i, text in enumerate(inputs)
        ]
        return httpx2.Response(200, json={"data": list(reversed(data))})

    endpoint.handler = reordered
    notes = [("A", None, "x"), ("B", None, "xxxx"), ("C", None, "xxxxxxxx")]
    result = embeddings.embed_passages(notes)
    for (title, description, body), vector in zip(notes, result, strict=True):
        text = embeddings.passage_text(title, description, body)
        expected = endpoint.vector_for(text)
        norm = math.sqrt(sum(v * v for v in expected))
        assert list(vector) == pytest.approx([v / norm for v in expected], abs=1e-6)


# --- the model id -----------------------------------------------------------


def test_model_id_is_the_name_then_name_and_dimension_once_known(
    endpoint: FakeEndpoint,
) -> None:
    assert embeddings.model_id() == MODEL
    embeddings.embed_query("ciao")
    assert embeddings.model_id() == f"{MODEL}/4"
    assert endpoint.dimension == 4


# --- an endpoint that is down, slow or wrong ----------------------------------


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


def _server_error(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(500, text="boom")


def _timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("too slow", request=request)


def _not_json(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, text="<html>not an API</html>")


def _wrong_count(_request: httpx2.Request) -> httpx2.Response:
    data = [{"index": i, "embedding": [1.0]} for i in range(2)]
    return httpx2.Response(200, json={"data": data})


def _ragged(_request: httpx2.Request) -> httpx2.Response:
    data = [{"index": 0, "embedding": [1.0, 2.0]}, {"index": 1, "embedding": [1.0]}]
    return httpx2.Response(200, json={"data": data})


def _zero(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"data": [{"index": 0, "embedding": [0.0, 0.0]}]})


def _not_numbers(_request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json={"data": [{"index": 0, "embedding": ["a", "b"]}]})


@pytest.mark.parametrize(
    "handler",
    [
        _unreachable,
        _server_error,
        _timeout,
        _not_json,
        _wrong_count,
        _zero,
        _not_numbers,
        lambda r: httpx2.Response(401, json={"error": "bad key"}),
        lambda r: httpx2.Response(200, json={"data": "nope"}),
        lambda r: httpx2.Response(200, json=[1, 2, 3]),
    ],
)
def test_a_failing_endpoint_raises_the_typed_error(
    endpoint: FakeEndpoint, handler: Handler
) -> None:
    endpoint.handler = handler
    with pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_query("ciao")
    with pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_passages([("T", None, "b")])


def test_ragged_vectors_in_one_response_are_rejected(
    endpoint: FakeEndpoint,
) -> None:
    endpoint.handler = _ragged
    with pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_passages([("A", None, "a"), ("B", None, "b")])


def test_a_down_endpoint_is_logged_once_per_outage(
    endpoint: FakeEndpoint,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_000.0]
    monkeypatch.setattr(embeddings, "_clock", lambda: now[0])
    endpoint.handler = _unreachable
    with caplog.at_level(logging.INFO, logger="cerebrum.search.embeddings"):
        for _ in range(5):
            with pytest.raises(EmbeddingsUnavailableError):
                embeddings.embed_query("ciao")
            now[0] += embeddings.QUERY_RETRY_SECONDS
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert URL in warnings[0].getMessage()

        # Back up: say so once, and a new outage is reported again.
        endpoint.handler = None
        embeddings.embed_query("ciao")
        recovered = [r for r in caplog.records if "available again" in r.getMessage()]
        assert len(recovered) == 1
        endpoint.handler = _server_error
        with pytest.raises(EmbeddingsUnavailableError):
            # Not "ciao": that vector is remembered now.
            embeddings.embed_query("ciao di nuovo")
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


def test_the_api_key_never_reaches_the_log(
    endpoint: FakeEndpoint,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _enable(monkeypatch, api_key="sk-very-secret")
    endpoint.handler = _server_error
    with caplog.at_level(logging.DEBUG), pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_query("ciao")
    assert "sk-very-secret" not in caplog.text


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("http://embedder:8000", "http://embedder:8000"),
        ("https://user:pass@api.example.com/x", "https://api.example.com/x"),
        ("https://token@api.example.com", "https://api.example.com"),
    ],
)
def test_credentials_in_the_url_never_reach_the_log(url: str, shown: str) -> None:
    assert embeddings._shown(url) == shown  # pylint: disable=protected-access


def test_one_failed_batch_fails_the_whole_call(endpoint: FakeEndpoint) -> None:
    calls = 0

    def second_fails(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return _server_error(request)
        inputs = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": [1.0, 2.0]} for i, _ in enumerate(inputs)]
        return httpx2.Response(200, json={"data": data})

    endpoint.handler = second_fails
    notes = [(f"N{i}", None, "b") for i in range(20)]
    with pytest.raises(EmbeddingsUnavailableError):
        embeddings.embed_passages(notes)
    assert calls == 2


# --- ranking by distance ------------------------------------------------

STORED_MODEL = "test-model/8"


def _unit(values: list[float]) -> array[float]:
    norm = math.sqrt(sum(v * v for v in values))
    return array("f", [v / norm for v in values])


def _pseudo_random(seed: int, width: int = 8) -> list[float]:
    # A small deterministic generator, so the fixture needs no `random` state.
    state = seed * 2654435761 % 2**32
    out: list[float] = []
    for _ in range(width):
        state = (state * 1103515245 + 12345) % 2**31
        out.append(state / 2**30 - 1.0)
    return out


def _store(
    conn: sqlite3.Connection,
    path: str,
    vector: array[float] | None,
    model: str = STORED_MODEL,
) -> None:
    conn.execute(
        "INSERT INTO note_vectors (path, content_hash, model, vector) "
        "VALUES (?, 'h', ?, ?)",
        (path, model, None if vector is None else vectors.to_blob(vector)),
    )


def _distance(a: array[float], b: array[float]) -> float:
    return 1.0 - sum(x * y for x, y in zip(a, b, strict=True))


def _need_sqlite_vec(conn: sqlite3.Connection, reason: str) -> None:
    """Stop a test that needs the sqlite-vec engine when it did not load.
    Elsewhere that is a skip, since a Python build without extension
    loading is legitimate; CI sets CEREBRUM_REQUIRE_SQLITE_VEC=1 so a broken
    load fails the run instead of quietly leaving the fast path untested."""
    if distance_engine(conn) == "sqlite-vec":
        return
    if os.environ.get("CEREBRUM_REQUIRE_SQLITE_VEC") == "1":
        pytest.fail(
            f"CEREBRUM_REQUIRE_SQLITE_VEC=1, but sqlite-vec did not load: {reason}"
        )
    pytest.skip(reason)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    connection = connect_in_memory()
    yield connection
    connection.close()


@pytest.fixture(params=["python", "sqlite-vec"])
def engine(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    conn: sqlite3.Connection,
) -> str:
    name = str(request.param)
    if name == "sqlite-vec":
        _need_sqlite_vec(conn, "sqlite-vec cannot load in this Python")
    monkeypatch.setattr(vectors, "distance_engine", lambda _conn: name)
    return name


def test_blob_round_trip() -> None:
    vector = _unit([1.0, 2.0, 3.0])
    assert len(vectors.to_blob(vector)) == 12
    assert list(vectors.from_blob(vectors.to_blob(vector))) == list(vector)


def test_nearest_paths_orders_by_cosine_distance(
    conn: sqlite3.Connection, engine: str
) -> None:
    rows = {f"note-{i:02d}.md": _unit(_pseudo_random(i + 1)) for i in range(40)}
    for path, vec in rows.items():
        _store(conn, path, vec)
    query = _unit(_pseudo_random(99))
    expected = sorted(rows, key=lambda p: _distance(query, rows[p]))
    result = vectors.nearest_paths(conn, query, STORED_MODEL, 10)
    assert [path for path, _ in result] == expected[:10], engine
    assert [d for _, d in result] == sorted(d for _, d in result)
    assert result[0][1] == pytest.approx(_distance(query, rows[expected[0]]), abs=1e-5)


def test_the_two_engines_return_the_same_order(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(60):
        scale = 1 + i % 3  # unnormalised too
        _store(conn, f"n{i}.md", array("f", [v * scale for v in _pseudo_random(i + 1)]))
    query = _unit(_pseudo_random(1234))
    monkeypatch.setattr(vectors, "distance_engine", lambda _conn: "python")
    by_python = vectors.nearest_paths(conn, query, STORED_MODEL, 25)
    _need_sqlite_vec(conn, "sqlite-vec cannot load in this Python")
    monkeypatch.setattr(vectors, "distance_engine", lambda _conn: "sqlite-vec")
    by_sql = vectors.nearest_paths(conn, query, STORED_MODEL, 25)
    assert [p for p, _ in by_python] == [p for p, _ in by_sql]
    assert [d for _, d in by_python] == pytest.approx([d for _, d in by_sql], abs=1e-5)


def test_nearest_paths_ignores_other_models_null_vectors_and_wrong_widths(
    conn: sqlite3.Connection, engine: str
) -> None:
    query = _unit(_pseudo_random(3))
    _store(conn, "far.md", array("f", [-v for v in query]))
    _store(conn, "other-model.md", query, model="other-model/8")
    _store(conn, "pending.md", None)
    _store(conn, "wrong-width.md", array("f", [1.0] * 5))
    result = vectors.nearest_paths(conn, query, STORED_MODEL, 10)
    assert [path for path, _ in result] == ["far.md"], engine
    assert result[0][1] == pytest.approx(2.0, abs=1e-5)


def test_nearest_paths_with_nothing_stored_or_a_zero_query(
    conn: sqlite3.Connection, engine: str
) -> None:
    query = array("f", [1.0] * 8)
    assert vectors.nearest_paths(conn, query, STORED_MODEL, 5) == [], engine
    _store(conn, "a.md", query)
    assert vectors.nearest_paths(conn, array("f", [0.0] * 8), STORED_MODEL, 5) == []
    assert vectors.nearest_paths(conn, query, STORED_MODEL, 0) == []


def test_equal_distances_go_by_path(conn: sqlite3.Connection, engine: str) -> None:
    query = _unit([1.0] * 8)
    for path in ("b.md", "c.md", "a.md"):
        _store(conn, path, query)
    result = vectors.nearest_paths(conn, query, STORED_MODEL, 5)
    assert [path for path, _ in result] == ["a.md", "b.md", "c.md"], engine


def test_the_active_engine_is_reported(conn: sqlite3.Connection) -> None:
    can_load = hasattr(sqlite3.Connection, "enable_load_extension")
    assert distance_engine(conn) in ("sqlite-vec", "python")
    if not can_load:
        assert distance_engine(conn) == "python"
    else:
        # A Python that can load extensions must end up on the fast engine;
        # settling for the fallback is the silent regression to catch.
        _need_sqlite_vec(conn, "sqlite-vec did not load although this Python can")


def test_the_require_flag_turns_a_missing_engine_into_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(db, "_load_sqlite_vec", lambda _conn: None)
    bare = connect_in_memory()
    try:
        monkeypatch.delenv("CEREBRUM_REQUIRE_SQLITE_VEC", raising=False)
        with pytest.raises(pytest.skip.Exception):
            _need_sqlite_vec(bare, "no engine")
        monkeypatch.setenv("CEREBRUM_REQUIRE_SQLITE_VEC", "1")
        with pytest.raises(pytest.fail.Exception, match="did not load"):
            _need_sqlite_vec(bare, "no engine")
    finally:
        bare.close()


def test_the_python_fallback_ranks_like_sqlite_vec(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback is a real connection whose extension never loaded (not
    a patched engine name), so it covers the path a Python without
    extension loading takes."""
    monkeypatch.setattr(db, "_load_sqlite_vec", lambda _conn: None)
    fallback = connect_in_memory()
    try:
        assert distance_engine(fallback) == "python"
        rows = {
            f"n{i:02d}.md": array("f", [v * (1 + i % 3) for v in _pseudo_random(i + 1)])
            for i in range(30)
        }
        for target in (fallback, conn):
            for path, vec in rows.items():
                _store(target, path, vec)
        query = _unit(_pseudo_random(4321))

        expected = sorted(rows, key=lambda p: _distance(query, _unit(list(rows[p]))))[
            :12
        ]
        by_python = vectors.nearest_paths(fallback, query, STORED_MODEL, 12)
        assert [path for path, _ in by_python] == expected

        # Same fixture through sqlite-vec, where this Python can load it.
        _need_sqlite_vec(conn, "sqlite-vec cannot load in this Python")
        by_sql = vectors.nearest_paths(conn, query, STORED_MODEL, 12)
        assert [p for p, _ in by_python] == [p for p, _ in by_sql]
        assert [d for _, d in by_python] == pytest.approx(
            [d for _, d in by_sql], abs=1e-5
        )
    finally:
        fallback.close()
