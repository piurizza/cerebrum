"""The embedding worker (U4, R5, R7, R3; KTD4, KTD5; AE4).

Notes get their vectors in the background, outside the index write lock, so
a save never waits for the model. Every test talks to a fake OpenAI-style
endpoint through `httpx2.MockTransport`; nothing touches the network. The
unit tests drive the worker one pass at a time (`run_once`), so they need no
thread and no sleep; the app-level tests start the real thread and wait for
it with `wait_idle`, which returns once nothing is pending.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from array import array
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.index.db import connect, search_notes, write_lock
from cerebrum.index.indexer import (
    PendingRenameCache,
    rebuild_index,
    remove_note,
    upsert_note,
)
from cerebrum.main import create_app
from cerebrum.search import embeddings, vectors
from cerebrum.search.embeddings import EmbeddingsRejectedError
from cerebrum.search.worker import (
    EmbeddingWorker,
    start_embedding_worker,
)
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime
from tests.mcp_test_support import (
    issue_test_access_token,
    set_test_app_env,
    wait_for_indexing,
)
from tests.test_embeddings import (  # noqa: F401  # pylint: disable=unused-import
    FakeEndpoint,
    Handler,
    _embeddings_env,
    _enable,
)
from tests.test_vault_routes import vault_config

URL = "http://embedder.test:8000"
MODEL = "intfloat/multilingual-e5-small"
DIMENSION = 4


class TextEndpoint(FakeEndpoint):
    """A fake endpoint whose vector depends on the whole text, so two notes
    get two different directions (the base class's vectors are all
    parallel)."""

    def vector_for(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode()).digest()
        return [1.0 + digest[i] for i in range(self.dimension)]

    @property
    def texts(self) -> list[str]:
        return [text for body in self.bodies for text in cast(list[str], body["input"])]


class Clock:
    """A clock the test moves, for the outage backoff."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def endpoint(monkeypatch: pytest.MonkeyPatch) -> TextEndpoint:
    fake = TextEndpoint(dimension=DIMENSION)
    embeddings.use_transport(httpx2.MockTransport(fake))
    _enable(monkeypatch)
    return fake


# --- a vault and a worker to drive by hand ---------------------------------


@pytest.fixture
def runtime(vault: Path) -> Iterator[VaultRuntime]:
    conn = connect(vault / ".cerebrum" / "index.sqlite3")
    yield _runtime(conn, vault)
    conn.close()


def _runtime(
    conn: sqlite3.Connection, root: Path, name: str = "default"
) -> VaultRuntime:
    config = vault_config(name, is_default=name == "default")
    return VaultRuntime(
        config=config.__class__(**{**config.__dict__, "root": root}),
        conn=conn,
        pending_renames=PendingRenameCache(30),
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def worker(clock: Clock) -> EmbeddingWorker:
    return EmbeddingWorker(clock=clock)


def _note(title: str, body: str, description: str | None = None) -> str:
    front = f"---\ntitle: {title}\n"
    if description:
        front += f"description: {description}\n"
    return f"{front}---\n{body}\n"


def _save(runtime: VaultRuntime, path: str, title: str, body: str, **kw: str) -> str:
    """Write a note and index it the way a save does; returns its text."""
    text = _note(title, body, kw.get("description"))
    (runtime.config.root / path).write_text(text, encoding="utf-8")
    upsert_note(runtime.conn, runtime.config.root, path)
    return text


def _passage(endpoint: TextEndpoint, title: str, body: str) -> array[float]:
    text = embeddings.passage_text(title, None, body)
    raw = endpoint.vector_for(text)
    norm = sum(v * v for v in raw) ** 0.5
    return array("f", (v / norm for v in raw))


def _rows(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    with write_lock:
        rows = conn.execute("SELECT * FROM note_vectors").fetchall()
    return {row["path"]: row for row in rows}


def _hash_of(conn: sqlite3.Connection, path: str) -> str:
    with write_lock:
        row = conn.execute(
            "SELECT content_hash FROM notes WHERE path = ?", (path,)
        ).fetchone()
    return str(row["content_hash"])


def _drain(worker: EmbeddingWorker) -> None:
    for _ in range(100):
        if not worker.run_once():
            return
    pytest.fail("the worker never ran out of work")


# --- R5, AE4: a save is searchable at once and embedded shortly after -------


def test_a_saved_note_is_keyword_searchable_at_once_and_embedded_after(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "deploy.md", "Deploy", "Rolling out the release")
    worker.register(runtime)

    assert [h.path for h in search_notes(runtime.conn, "rolling")] == ["deploy.md"]
    assert not endpoint.requests
    assert not _rows(runtime.conn)

    _drain(worker)

    row = _rows(runtime.conn)["deploy.md"]
    assert row["content_hash"] == _hash_of(runtime.conn, "deploy.md")
    assert row["model"] == embeddings.model_id() == f"{MODEL}/{DIMENSION}"
    assert row["vector"] is not None
    nearest = vectors.nearest_paths(
        runtime.conn,
        _passage(endpoint, "Deploy", "Rolling out the release"),
        embeddings.model_id(),
        5,
    )
    assert [path for path, _ in nearest] == ["deploy.md"]
    assert nearest[0][1] == pytest.approx(0.0, abs=1e-5)


def test_the_note_text_is_title_description_and_the_opening_of_the_body(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    long_body = "parola " * 3_000
    _save(runtime, "a.md", "Titolo", long_body, description="Una descrizione")
    worker.register(runtime)
    _drain(worker)

    (text,) = endpoint.texts
    assert text.startswith("passage: Titolo\nUna descrizione\nparola parola")
    assert len(text) <= embeddings.MAX_PASSAGE_CHARS + len("passage: ")


def test_a_pass_embeds_one_batch_and_reports_more_work_newest_first(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    for i in range(20):
        _save(runtime, f"n{i:02}.md", f"N{i}", f"corpo numero {i}")
        os.utime(runtime.config.root / f"n{i:02}.md", (1_000 + i, 1_000 + i))
    rebuild_index(runtime.conn, runtime.config.root)
    worker.register(runtime)

    assert worker.run_once() is True
    assert len(endpoint.requests) == 1
    assert set(_rows(runtime.conn)) == {f"n{i:02}.md" for i in range(12, 20)}
    _drain(worker)
    assert len(_rows(runtime.conn)) == 20


@pytest.mark.usefixtures("endpoint")
def test_every_registered_vault_is_served_in_one_pass(
    vault: Path,
    tmp_path: Path,
    worker: EmbeddingWorker,
) -> None:
    other_root = tmp_path / "other"
    other_root.mkdir()
    other_conn = connect(other_root / ".cerebrum" / "index.sqlite3")
    first_conn = connect(vault / ".cerebrum" / "index.sqlite3")
    first, other = _runtime(first_conn, vault), _runtime(other_conn, other_root, "work")
    try:
        _save(first, "a.md", "A", "alpha")
        _save(other, "b.md", "B", "beta")
        worker.register(first)
        worker.register(other)
        worker.run_once()
        assert set(_rows(first_conn)) == {"a.md"}
        assert set(_rows(other_conn)) == {"b.md"}
    finally:
        first_conn.close()
        other_conn.close()


# --- an unchanged note is never embedded twice ------------------------------


def test_editing_a_note_embeds_it_again_once(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "first draft")
    worker.register(runtime)
    _drain(worker)
    assert len(endpoint.texts) == 1

    _save(runtime, "a.md", "A", "second draft")
    _drain(worker)
    _drain(worker)

    assert len(endpoint.texts) == 2
    assert "second draft" in endpoint.texts[1]
    assert _rows(runtime.conn)["a.md"]["content_hash"] == _hash_of(runtime.conn, "a.md")


def test_a_backstop_rescan_and_a_restart_do_not_embed_unchanged_notes(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "stable")
    worker.register(runtime)
    _drain(worker)
    assert len(endpoint.requests) == 1

    # The backstop rewrites every note whose mtime moved (here: all of them).
    os.utime(runtime.config.root / "a.md", (5_000, 5_000))
    rebuild_index(runtime.conn, runtime.config.root)
    _drain(worker)
    assert len(endpoint.requests) == 1

    # A restart: a new worker, a process that has not yet learned the
    # model's width (so its id is the bare name), over the same index.
    embeddings.reset_state()
    restarted = EmbeddingWorker()
    restarted.register(runtime)
    _drain(restarted)
    assert len(endpoint.requests) == 1


def test_a_model_change_embeds_every_note_again(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("a", "b", "c"):
        _save(runtime, f"{name}.md", name.upper(), f"text {name}")
    worker.register(runtime)
    _drain(worker)
    assert len(endpoint.texts) == 3

    _enable(monkeypatch, model="nomic-embed-text")
    embeddings.reset_state()
    _drain(worker)

    assert len(endpoint.texts) == 6
    assert {row["model"] for row in _rows(runtime.conn).values()} == {
        f"nomic-embed-text/{DIMENSION}"
    }
    assert endpoint.bodies[-1]["model"] == "nomic-embed-text"
    # And nothing more to do once they are all current.
    _drain(worker)
    assert len(endpoint.texts) == 6


def test_a_model_that_changes_width_embeds_every_note_again(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "text")
    worker.register(runtime)
    _drain(worker)
    endpoint.dimension = 6
    embeddings.reset_state()
    # Same name, but the vector has another width; the old one is still
    # recognised by name until a new answer shows the width...
    _drain(worker)
    assert len(endpoint.texts) == 1
    # ...and an edit brings the new width in, with the new id stored.
    _save(runtime, "a.md", "A", "text two")
    _drain(worker)
    assert _rows(runtime.conn)["a.md"]["model"] == f"{MODEL}/6"


# --- a rejected note is marked, an outage is not -----------------------------


def _reject_text(poison: str) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        inputs = json.loads(request.content)["input"]
        if any(poison in text for text in inputs):
            return httpx2.Response(422, json={"error": "input too weird"})
        endpoint = FakeEndpoint(DIMENSION)
        data = [
            {"index": i, "embedding": endpoint.vector_for(text)}
            for i, text in enumerate(inputs)
        ]
        return httpx2.Response(200, json={"data": data})

    return handler


def test_a_rejected_note_is_marked_and_logged_once_and_not_retried(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint.handler = _reject_text("POISON")
    _save(runtime, "good.md", "Good", "fine text")
    _save(runtime, "bad.md", "Bad", "POISON inside")
    _save(runtime, "also-good.md", "Also", "more fine text")
    worker.register(runtime)

    with caplog.at_level(logging.INFO, logger="cerebrum.search.worker"):
        _drain(worker)
        calls = len(endpoint.requests)
        _drain(worker)
        _drain(worker)

    rows = _rows(runtime.conn)
    assert rows["good.md"]["vector"] is not None
    assert rows["also-good.md"]["vector"] is not None
    assert rows["bad.md"]["vector"] is None
    assert rows["bad.md"]["content_hash"] == _hash_of(runtime.conn, "bad.md")
    # Still found by keyword.
    assert [h.path for h in search_notes(runtime.conn, "poison")] == ["bad.md"]
    # Retried never: no request after the first drain.
    assert len(endpoint.requests) == calls
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "bad.md" in warnings[0].getMessage()
    # The rejected note is not a candidate in a search by meaning.
    nearest = vectors.nearest_paths(
        runtime.conn, array("f", [1.0] * DIMENSION), embeddings.model_id(), 10
    )
    assert "bad.md" not in {path for path, _ in nearest}


def test_a_rejected_note_is_tried_again_when_it_changes_or_the_model_does(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint.handler = _reject_text("POISON")
    _save(runtime, "bad.md", "Bad", "POISON")
    worker.register(runtime)
    _drain(worker)
    assert _rows(runtime.conn)["bad.md"]["vector"] is None

    _save(runtime, "bad.md", "Bad", "cleaned up")
    _drain(worker)
    assert _rows(runtime.conn)["bad.md"]["vector"] is not None

    _save(runtime, "bad.md", "Bad", "POISON again")
    _drain(worker)
    assert _rows(runtime.conn)["bad.md"]["vector"] is None
    asked = len(endpoint.requests)
    _enable(monkeypatch, model="other-model")
    embeddings.reset_state()
    endpoint.handler = None
    _drain(worker)
    assert len(endpoint.requests) > asked
    assert _rows(runtime.conn)["bad.md"]["vector"] is not None


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


def _timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        _unreachable,
        _timeout,
        lambda r: httpx2.Response(500, text="boom"),
        lambda r: httpx2.Response(503, text="loading the model"),
        lambda r: httpx2.Response(401, json={"error": "bad key"}),
        lambda r: httpx2.Response(429, json={"error": "slow down"}),
        lambda r: httpx2.Response(200, text="<html>not an API</html>"),
    ],
)
def test_an_outage_marks_nothing_and_backs_off(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    clock: Clock,
    handler: Handler,
) -> None:
    endpoint.handler = handler
    _save(runtime, "a.md", "A", "alpha")
    _save(runtime, "b.md", "B", "beta")
    worker.register(runtime)

    assert worker.run_once() is False
    assert len(endpoint.requests) == 1
    assert not _rows(runtime.conn)
    assert worker.backoff_seconds > 0

    # Inside the backoff nothing is sent, however often the worker wakes.
    clock.now += worker.backoff_seconds - 0.5
    worker.signal()
    assert worker.run_once() is False
    assert len(endpoint.requests) == 1

    # Past it, and the endpoint answering again, the notes are embedded.
    clock.now += 1
    endpoint.handler = None
    _drain(worker)
    assert set(_rows(runtime.conn)) == {"a.md", "b.md"}
    assert worker.backoff_seconds == 0


def test_the_backoff_doubles_and_is_bounded(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    clock: Clock,
) -> None:
    endpoint.handler = _unreachable
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)
    delays = []
    for _ in range(12):
        worker.run_once()
        delays.append(worker.backoff_seconds)
        clock.now += worker.backoff_seconds
    assert delays[:4] == [delays[0], 2 * delays[0], 4 * delays[0], 8 * delays[0]]
    assert max(delays) == 300
    assert delays[-1] == 300


def test_an_outage_is_logged_once_by_the_client_and_the_worker_stays_quiet(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint.handler = _unreachable
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)
    with caplog.at_level(logging.INFO):
        for _ in range(4):
            worker.run_once()
            clock.now += 1_000
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].name == "cerebrum.search.embeddings"


def test_the_client_tells_a_rejection_from_an_outage() -> None:
    assert issubclass(EmbeddingsRejectedError, embeddings.EmbeddingsUnavailableError)


@pytest.mark.parametrize("status", [400, 413, 422])
def test_per_text_http_errors_are_rejections(
    endpoint: TextEndpoint, status: int
) -> None:
    endpoint.handler = lambda r: httpx2.Response(status, json={"error": "no"})
    with pytest.raises(EmbeddingsRejectedError):
        embeddings.embed_passages([("T", None, "b")])


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 502, 503])
def test_other_http_errors_are_not_rejections(
    endpoint: TextEndpoint, status: int
) -> None:
    endpoint.handler = lambda r: httpx2.Response(status, text="no")
    with pytest.raises(embeddings.EmbeddingsUnavailableError) as raised:
        embeddings.embed_passages([("T", None, "b")])
    assert not isinstance(raised.value, EmbeddingsRejectedError)


def test_a_rejection_does_not_report_the_endpoint_as_down(
    endpoint: TextEndpoint, caplog: pytest.LogCaptureFixture
) -> None:
    endpoint.handler = lambda r: httpx2.Response(422, json={"error": "no"})
    with caplog.at_level(logging.INFO), pytest.raises(EmbeddingsRejectedError):
        embeddings.embed_passages([("T", None, "b")])
    assert not [r for r in caplog.records if r.name.startswith("cerebrum")]


# --- a note edited while it is being embedded -------------------------------


def test_a_note_edited_in_flight_drops_the_stale_result_and_embeds_the_new_text(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "before the edit")
    worker.register(runtime)
    edited = threading.Event()

    def edit_then_answer(request: httpx2.Request) -> httpx2.Response:
        if not edited.is_set():
            edited.set()
            _save(runtime, "a.md", "A", "after the edit")
        return answer_without_handler(request)

    def answer_without_handler(request: httpx2.Request) -> httpx2.Response:
        inputs = json.loads(request.content)["input"]
        data = [
            {"index": i, "embedding": endpoint.vector_for(text)}
            for i, text in enumerate(inputs)
        ]
        return httpx2.Response(200, json={"data": data})

    endpoint.handler = edit_then_answer
    assert worker.run_once() is True  # the dropped result asks for another pass
    assert "a.md" not in _rows(runtime.conn)

    _drain(worker)
    assert endpoint.texts[-1].endswith("after the edit")
    assert _rows(runtime.conn)["a.md"]["content_hash"] == _hash_of(runtime.conn, "a.md")


# --- deleting, unregistering ------------------------------------------------


@pytest.mark.usefixtures("endpoint")
def test_deleting_a_note_removes_its_vector(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
) -> None:
    _save(runtime, "a.md", "A", "alpha")
    _save(runtime, "b.md", "B", "beta")
    worker.register(runtime)
    _drain(worker)
    assert set(_rows(runtime.conn)) == {"a.md", "b.md"}

    (runtime.config.root / "a.md").unlink()
    remove_note(runtime.conn, "a.md")

    assert set(_rows(runtime.conn)) == {"b.md"}


def test_an_unregistered_vault_is_not_served_again(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)
    assert worker.vault_names() == ["default"]
    worker.unregister(runtime)
    assert worker.vault_names() == []

    assert worker.run_once() is False
    assert not endpoint.requests
    assert not _rows(runtime.conn)


def test_a_vault_removed_while_its_batch_is_in_flight_gets_no_vector(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)

    def remove_then_answer(request: httpx2.Request) -> httpx2.Response:
        worker.unregister(runtime)
        inputs = json.loads(request.content)["input"]
        data = [
            {"index": i, "embedding": endpoint.vector_for(text)}
            for i, text in enumerate(inputs)
        ]
        return httpx2.Response(200, json={"data": data})

    endpoint.handler = remove_then_answer
    worker.run_once()
    assert not _rows(runtime.conn)


def test_a_removed_runtime_is_skipped(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)
    runtime.removed = True
    worker.run_once()
    assert not endpoint.requests


@pytest.mark.usefixtures("endpoint")
def test_one_vault_failing_does_not_stop_the_others(
    vault: Path,
    tmp_path: Path,
    worker: EmbeddingWorker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other_root = tmp_path / "other"
    other_root.mkdir()
    broken_conn = connect(other_root / ".cerebrum" / "index.sqlite3")
    good_conn = connect(vault / ".cerebrum" / "index.sqlite3")
    broken, good = (
        _runtime(broken_conn, other_root, "work"),
        _runtime(good_conn, vault),
    )
    try:
        _save(good, "a.md", "A", "alpha")
        worker.register(broken)
        worker.register(good)
        broken_conn.close()
        with caplog.at_level(logging.WARNING):
            worker.run_once()
        assert set(_rows(good_conn)) == {"a.md"}
        assert any("work" in r.getMessage() for r in caplog.records)
    finally:
        good_conn.close()


# --- the thread -------------------------------------------------------------


@pytest.mark.usefixtures("endpoint")
def test_the_thread_embeds_a_note_when_the_index_is_written(
    runtime: VaultRuntime,
) -> None:
    worker = EmbeddingWorker()
    worker.start()
    try:
        worker.register(runtime)
        _save(runtime, "a.md", "A", "alpha")
        assert worker.wait_idle()
        assert set(_rows(runtime.conn)) == {"a.md"}
        _save(runtime, "b.md", "B", "beta")
        assert worker.wait_idle()
        assert set(_rows(runtime.conn)) == {"a.md", "b.md"}
    finally:
        worker.stop()


def test_stop_waits_for_the_current_batch_then_ends_the_thread(
    runtime: VaultRuntime, endpoint: TextEndpoint
) -> None:
    started, release = threading.Event(), threading.Event()
    real = endpoint.vector_for

    def blocked(request: httpx2.Request) -> httpx2.Response:
        started.set()
        assert release.wait(10)
        inputs = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": real(text)} for i, text in enumerate(inputs)]
        return httpx2.Response(200, json={"data": data})

    endpoint.handler = blocked
    worker = EmbeddingWorker()
    worker.start()
    worker.register(runtime)
    _save(runtime, "a.md", "A", "alpha")
    assert started.wait(10)

    stopped = threading.Event()
    stopper = threading.Thread(target=lambda: (worker.stop(), stopped.set()))
    stopper.start()
    assert not stopped.wait(0.3), "stop() returned with a batch in flight"
    release.set()
    assert stopped.wait(10)
    stopper.join()
    # The batch that was in flight is kept, and the thread is gone.
    assert set(_rows(runtime.conn)) == {"a.md"}
    assert not worker.is_running


def test_stop_without_start_and_twice_is_harmless() -> None:
    worker = EmbeddingWorker()
    worker.stop()
    worker.start()
    worker.stop()
    worker.stop()


def test_wait_idle_times_out_while_a_batch_is_stuck(
    runtime: VaultRuntime, endpoint: TextEndpoint
) -> None:
    release = threading.Event()
    endpoint.handler = lambda r: (release.wait(10), httpx2.Response(500))[1]
    worker = EmbeddingWorker()
    worker.start()
    try:
        worker.register(runtime)
        _save(runtime, "a.md", "A", "alpha")
        assert worker.wait_idle(timeout=0.2) is False
    finally:
        release.set()
        worker.stop()


# --- off means off (R3) -----------------------------------------------------


def test_without_an_endpoint_no_worker_and_no_thread_exist() -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"data": []})

    embeddings.use_transport(httpx2.MockTransport(handler))
    before = {t.name for t in threading.enumerate()}
    assert start_embedding_worker() is None
    assert {t.name for t in threading.enumerate()} == before
    assert not calls


@pytest.mark.usefixtures("endpoint")
def test_with_an_endpoint_the_worker_thread_is_named_and_stoppable() -> None:
    worker = start_embedding_worker()
    assert worker is not None and worker.is_running
    assert "cerebrum-embedding-worker" in {t.name for t in threading.enumerate()}
    worker.stop()
    assert "cerebrum-embedding-worker" not in {t.name for t in threading.enumerate()}


def test_an_app_without_an_endpoint_starts_no_worker_and_logs_nothing(
    authenticated_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[httpx2.Request] = []
    embeddings.use_transport(
        httpx2.MockTransport(lambda r: calls.append(r) or httpx2.Response(500))
    )
    app = cast(FastAPI, authenticated_client.app)
    assert app.state.embedding_worker is None
    with caplog.at_level(logging.DEBUG, logger="cerebrum.search"):
        authenticated_client.put("/api/notes/a.md", content=_note("A", "alpha"))
        authenticated_client.get("/api/search", params={"q": "alpha"})
    assert not calls
    assert not caplog.records
    assert "cerebrum-embedding-worker" not in {t.name for t in threading.enumerate()}


# --- through the app --------------------------------------------------------


@pytest.fixture
def semantic_client(
    endpoint: TextEndpoint, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """The app with the endpoint configured, signed in. `endpoint` is listed
    first so the variables are set before the app is built."""
    del endpoint
    set_test_app_env(vault, monkeypatch)
    app = create_app()
    with TestClient(app) as client:
        wait_for_indexing(client)
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        yield client
    get_settings.cache_clear()


def _app_worker(client: TestClient) -> EmbeddingWorker:
    worker = cast(FastAPI, client.app).state.embedding_worker
    assert worker is not None
    return cast(EmbeddingWorker, worker)


def _conn(client: TestClient, name: str = "default") -> sqlite3.Connection:
    return cast(FastAPI, client.app).state.vaults[name].conn


def test_ae4_a_note_saved_through_the_api_is_found_by_keyword_then_by_meaning(
    semantic_client: TestClient, endpoint: TextEndpoint
) -> None:
    saved = semantic_client.put(
        "/api/notes/ship.md", content=_note("Ship", "release procedure")
    )
    assert saved.status_code in (200, 201)

    # The same request cycle: found by keyword, nothing embedded yet or not.
    found = semantic_client.get("/api/search", params={"q": "procedure"}).json()
    assert [n["path"] for n in found] == ["ship.md"]

    assert _app_worker(semantic_client).wait_idle()
    nearest = vectors.nearest_paths(
        _conn(semantic_client),
        _passage(endpoint, "Ship", "release procedure"),
        embeddings.model_id(),
        3,
    )
    assert [path for path, _ in nearest] == ["ship.md"]


def test_a_save_does_not_wait_for_the_endpoint(
    semantic_client: TestClient, endpoint: TextEndpoint
) -> None:
    worker = _app_worker(semantic_client)
    assert worker.wait_idle()
    arrived, release = threading.Event(), threading.Event()
    real = endpoint.vector_for

    def blocked(request: httpx2.Request) -> httpx2.Response:
        inputs = json.loads(request.content)["input"]
        # Only the worker's passages are stuck; a search's query is answered.
        if not all(text.startswith("query: ") for text in inputs):
            arrived.set()
            assert release.wait(30)
        data = [{"index": i, "embedding": real(text)} for i, text in enumerate(inputs)]
        return httpx2.Response(200, json={"data": data})

    endpoint.handler = blocked
    try:
        first = semantic_client.put("/api/notes/a.md", content=_note("A", "alpha"))
        assert arrived.wait(10)  # the worker is inside the endpoint, stuck
        began = time.perf_counter()
        second = semantic_client.put("/api/notes/b.md", content=_note("B", "beta"))
        found = semantic_client.get("/api/search", params={"q": "beta"}).json()
        elapsed = time.perf_counter() - began
        assert first.status_code in (200, 201) and second.status_code in (200, 201)
        assert [n["path"] for n in found] == ["b.md"]
        assert elapsed < 5
    finally:
        release.set()
    assert worker.wait_idle()
    assert set(_rows(_conn(semantic_client))) == {"a.md", "b.md"}


def test_deleting_through_the_api_removes_the_vector(
    semantic_client: TestClient,
) -> None:
    semantic_client.put("/api/notes/a.md", content=_note("A", "alpha"))
    assert _app_worker(semantic_client).wait_idle()
    assert "a.md" in _rows(_conn(semantic_client))

    deleted = semantic_client.delete("/api/notes/a.md")
    assert deleted.status_code in (200, 204)
    assert "a.md" not in _rows(_conn(semantic_client))


@pytest.mark.usefixtures("endpoint")
def test_a_vault_registers_when_its_scan_ends_and_existing_notes_get_vectors(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R7: the first start after an upgrade scans the vault, then embeds
    every note in the background."""
    for i in range(11):
        (vault / f"n{i}.md").write_text(_note(f"N{i}", f"corpo {i}"), encoding="utf-8")
    set_test_app_env(vault, monkeypatch)
    with TestClient(create_app()) as client:
        wait_for_indexing(client)
        worker = _app_worker(client)
        assert worker.vault_names() == ["default"]
        assert worker.wait_idle()
        assert len(_rows(_conn(client))) == 11
    get_settings.cache_clear()


@pytest.mark.usefixtures("endpoint")
def test_the_app_stops_the_worker_at_shutdown(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_test_app_env(vault, monkeypatch)
    with TestClient(create_app()) as client:
        worker = _app_worker(client)
        assert worker.is_running
    assert not worker.is_running
    get_settings.cache_clear()


@pytest.mark.usefixtures("endpoint")
def test_removing_a_runtime_vault_unregisters_it(
    tmp_path: Path,
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = tmp_path / "vaults"
    base.mkdir()
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(base))
    set_test_app_env(vault, monkeypatch)
    with TestClient(create_app()) as client:
        wait_for_indexing(client)
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        created = client.post("/api/vaults", json={"name": "extra"})
        assert created.status_code == 201, created.text
        wait_for_indexing(client)
        worker = _app_worker(client)
        assert worker.vault_names() == ["default", "extra"]

        removed = client.delete("/api/vaults/extra")
        assert removed.status_code in (200, 204), removed.text
        assert worker.vault_names() == ["default"]
    get_settings.cache_clear()


@pytest.mark.usefixtures("endpoint")
def test_the_worker_runs_when_the_watcher_is_off(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    (vault / "a.md").write_text(_note("A", "alpha"), encoding="utf-8")
    set_test_app_env(vault, monkeypatch)
    with TestClient(create_app()) as client:
        wait_for_indexing(client)
        assert _app_worker(client).wait_idle()
        assert set(_rows(_conn(client))) == {"a.md"}
    get_settings.cache_clear()
