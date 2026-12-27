"""The embedding worker when the endpoint fails (U4, R5; KTD4): a text it
refuses is marked and not asked again, an outage marks nothing and backs
off, and one failing note cannot hold back the rest. Split from
`test_embedding_worker.py`, whose fixtures and helpers these tests share.
"""

from __future__ import annotations

import json
import logging
from array import array

import httpx2
import pytest

from cerebrum.index.db import search_notes
from cerebrum.search import embeddings, vectors
from cerebrum.search.embeddings import EmbeddingsRejectedError
from cerebrum.search.worker import EmbeddingWorker
from cerebrum.vaults import VaultRuntime

# The fixtures (`endpoint`, `runtime`, `clock`, `worker`) are the worker
# tests' own, imported so pytest finds them here too.
from tests.test_embedding_worker import (  # noqa: F401  # pylint: disable=unused-import
    DIMENSION,
    MODEL,
    Clock,
    TextEndpoint,
    _drain,
    _hash_of,
    _rows,
    _save,
    clock,
    endpoint,
    runtime,
    worker,
)
from tests.test_embeddings import (  # noqa: F401  # pylint: disable=unused-import
    FakeEndpoint,
    Handler,
    _embeddings_env,
    _enable,
)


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

    rows = _rows(runtime.index)
    assert rows["good.md"]["vector"] is not None
    assert rows["also-good.md"]["vector"] is not None
    assert rows["bad.md"]["vector"] is None
    assert rows["bad.md"]["content_hash"] == _hash_of(runtime.index, "bad.md")
    # Still found by keyword.
    assert [h.path for h in search_notes(runtime.index, "poison")] == ["bad.md"]
    # Retried never: no request after the first drain.
    assert len(endpoint.requests) == calls
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "bad.md" in warnings[0].getMessage()
    # The rejected note is not a candidate in a search by meaning.
    nearest = vectors.nearest_paths(
        runtime.index, array("f", [1.0] * DIMENSION), embeddings.model_id(), 10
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
    assert _rows(runtime.index)["bad.md"]["vector"] is None

    _save(runtime, "bad.md", "Bad", "cleaned up")
    _drain(worker)
    assert _rows(runtime.index)["bad.md"]["vector"] is not None

    _save(runtime, "bad.md", "Bad", "POISON again")
    _drain(worker)
    assert _rows(runtime.index)["bad.md"]["vector"] is None
    asked = len(endpoint.requests)
    _enable(monkeypatch, model="other-model")
    embeddings.reset_state()
    endpoint.handler = None
    _drain(worker)
    assert len(endpoint.requests) > asked
    assert _rows(runtime.index)["bad.md"]["vector"] is not None


def test_a_whole_batch_refused_is_an_outage_not_a_mark_on_every_note(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # An endpoint that refuses every request (a proxy, a wrong setting) is
    # not refusing the notes: none is marked, and once it is fixed they are
    # all embedded.
    endpoint.handler = lambda r: httpx2.Response(400, json={"error": "bad request"})
    for name in ("a", "b", "c"):
        _save(runtime, f"{name}.md", name.upper(), f"text {name}")
    worker.register(runtime)

    with caplog.at_level(logging.WARNING, logger="cerebrum.search.worker"):
        assert worker.run_once() is False
    assert not _rows(runtime.index)
    first = worker.backoff_seconds
    assert first > 0
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1 and "refused every note" in warnings[0]

    # Still refused: the backoff grows as for any outage.
    clock.now += first
    worker.run_once()
    assert worker.backoff_seconds == 2 * first

    clock.now += worker.backoff_seconds
    endpoint.handler = None
    _drain(worker)
    rows = _rows(runtime.index)
    assert set(rows) == {"a.md", "b.md", "c.md"}
    assert all(row["vector"] is not None for row in rows.values())


def test_a_note_the_endpoint_fails_on_does_not_hold_back_the_queue(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    # An HTTP 500 on one text, the others answered: asked one at a time,
    # that note is recorded like a refused one and the rest are embedded,
    # instead of the same batch failing on every retry.
    poison = _reject_text("POISON")

    def fail_on_poison(request: httpx2.Request) -> httpx2.Response:
        answer = poison(request)
        return (
            httpx2.Response(500, text="boom") if answer.status_code == 422 else answer
        )

    endpoint.handler = fail_on_poison
    _save(runtime, "good.md", "Good", "fine text")
    _save(runtime, "bad.md", "Bad", "POISON inside")
    _save(runtime, "also-good.md", "Also", "more fine text")
    worker.register(runtime)
    _drain(worker)

    rows = _rows(runtime.index)
    assert rows["good.md"]["vector"] is not None
    assert rows["also-good.md"]["vector"] is not None
    assert rows["bad.md"]["vector"] is None
    assert worker.backoff_seconds == 0


def test_an_endpoint_failing_on_every_note_is_an_outage(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    endpoint.handler = lambda r: httpx2.Response(500, text="boom")
    _save(runtime, "a.md", "A", "alpha")
    _save(runtime, "b.md", "B", "beta")
    worker.register(runtime)

    assert worker.run_once() is False
    assert not _rows(runtime.index)
    assert worker.backoff_seconds > 0


def test_a_single_note_failing_is_an_outage(
    runtime: VaultRuntime, worker: EmbeddingWorker, endpoint: TextEndpoint
) -> None:
    # Alone, a failing note can't be told from a failing service.
    endpoint.handler = lambda r: httpx2.Response(500, text="boom")
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)

    assert worker.run_once() is False
    assert not _rows(runtime.index)
    assert worker.backoff_seconds > 0


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


def _timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        _unreachable,
        _timeout,
        lambda r: httpx2.Response(502, text="bad gateway"),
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
    assert not _rows(runtime.index)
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
    assert set(_rows(runtime.index)) == {"a.md", "b.md"}
    assert worker.backoff_seconds == 0


def test_a_backoff_whose_work_went_away_ends_at_its_retry(
    runtime: VaultRuntime,
    worker: EmbeddingWorker,
    endpoint: TextEndpoint,
    clock: Clock,
) -> None:
    # The note waiting when the endpoint went down is gone by the retry: the
    # pass only asks whether the endpoint is back. Until it is the wait grows,
    # or the thread, its retry long due, would wake at once again and again.
    endpoint.handler = _unreachable
    _save(runtime, "a.md", "A", "alpha")
    worker.register(runtime)
    assert worker.run_once() is False
    assert worker.backoff_seconds > 0

    worker.unregister(runtime)
    clock.now += worker.backoff_seconds
    assert worker.run_once() is False
    assert worker.backoff_seconds == 10

    endpoint.handler = None
    clock.now += worker.backoff_seconds
    assert worker.run_once() is False
    assert worker.backoff_seconds == 0
    assert worker._wait_timeout() is None  # pylint: disable=protected-access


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


def test_a_service_that_a_search_found_down_is_asked_again(
    worker: EmbeddingWorker, endpoint: TextEndpoint, clock: Clock
) -> None:
    """With no note waiting, nothing else would find that it is back."""
    worker.start()
    try:
        assert worker.wait_idle()
        endpoint.handler = lambda _: httpx2.Response(503)
        with pytest.raises(embeddings.EmbeddingsUnavailableError):
            embeddings.embed_query("anything")
        assert worker.wait_idle()
        assert embeddings.is_down()
        assert worker.backoff_seconds > 0

        endpoint.handler = None
        clock.now += worker.backoff_seconds
        worker.signal()
        assert worker.wait_idle()
        assert not embeddings.is_down()
    finally:
        worker.stop()
