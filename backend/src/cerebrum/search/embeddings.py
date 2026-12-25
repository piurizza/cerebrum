"""Text embeddings for search by meaning, from an OpenAI-compatible endpoint.

Cerebrum holds no model. `CEREBRUM_EMBEDDINGS_URL` points at a service that
answers `POST {url}/v1/embeddings` the way OpenAI's does: Cerebrum's own
optional embedder image, or any other (Ollama, vLLM, a hosted API). Unset,
semantic search is off: `configured()` is False, nothing here makes a
request, and search stays keyword-only.

Whenever the endpoint cannot give vectors (unreachable, slow, an error, an
answer that is not embeddings) the functions raise `EmbeddingsUnavailableError`
and callers carry on without meaning. The first failure of an outage is
logged as a warning; the rest of that outage stays quiet, and the return is
logged once.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from array import array
from collections import OrderedDict
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2

from cerebrum.settings import Settings, get_settings

logger = logging.getLogger(__name__)

type Vector = array[float]

# Passages per request: a request's time grows with its size, and the
# request timeout applies to all of it.
BATCH_SIZE = 8
# A note's text is cut to this many characters before it is sent. The model
# reads at most 512 tokens (about 2,000 characters of Italian or English)
# and the server cuts by tokens too; this only keeps a huge note from
# crossing the wire. Title and description come first, so they survive.
MAX_PASSAGE_CHARS = 4_000
# HTTP answers that blame the text, not the service: bad request, too large,
# unprocessable. Any other error (401 and 429 included, which are about the
# key or the load) is an outage.
_REJECTED_STATUSES = frozenset({400, 413, 422})
# A search waits at most this long for its query's vector, then answers by
# keyword alone: someone is waiting for it. Background work keeps the
# configured timeout.
QUERY_TIMEOUT_SECONDS = 3.0
# After a query's vector could not be had, searches skip the endpoint this
# long instead of each waiting out the timeout during an outage.
QUERY_RETRY_SECONDS = 30.0
# Query vectors kept, the most recently used last: a search box sends the
# same words again as someone types and deletes, and agents repeat queries.
QUERY_CACHE_SIZE = 256

# Tests move this clock.
_clock = time.monotonic


class EmbeddingsUnavailableError(RuntimeError):
    """No embeddings could be had right now: no endpoint is configured, or
    it did not answer properly. Callers fall back to keyword search."""


class EmbeddingsRejectedError(EmbeddingsUnavailableError):
    """The endpoint answered, and refused this text: HTTP 400, 413 or 422.
    Unlike an outage it is about the input, so retrying the same text can
    only fail the same way; the worker records it and moves on. It does not
    count as the endpoint being down."""


class EmbeddingsServerError(EmbeddingsUnavailableError):
    """The endpoint answered HTTP 500: it failed on this request. That may
    be the service, or one text it cannot handle; only asking again one
    text at a time tells which (the worker does). Otherwise an outage."""


class _State:
    """What the process has learned about the endpoint."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.transport: httpx2.BaseTransport | None = None
        # Vector width, known after the first good answer.
        self.dimension: int | None = None
        # Whether the current outage has been logged.
        self.outage_logged = False
        # Told when an outage begins.
        self.outage_hook: Callable[[], None] | None = None
        # When a query's vector last could not be had (`_clock`), if since
        # then no request has succeeded.
        self.query_failed_at: float | None = None
        # (url, model, prefixed text) -> vector, see QUERY_CACHE_SIZE.
        self.queries: OrderedDict[tuple[str, str, str], Vector] = OrderedDict()


_STATE = _State()


def use_transport(transport: httpx2.BaseTransport | None) -> None:
    """Send every request through `transport` (tests pass an
    `httpx2.MockTransport`); None goes back to the network."""
    _STATE.transport = transport


def reset_state() -> None:
    """Forget the learned dimension and the outage state (tests, and a
    changed configuration)."""
    with _STATE.lock:
        _STATE.dimension = None
        _STATE.outage_logged = False
        _STATE.query_failed_at = None
        _STATE.queries.clear()


def configured() -> bool:
    """Whether an embeddings endpoint is set. Cheap: no request."""
    return get_settings().cerebrum_embeddings_url is not None


def is_down() -> bool:
    """Whether the endpoint's last answer was a failure. The worker asks it
    again until it answers (`check`)."""
    return _STATE.outage_logged


def on_outage(hook: Callable[[], None] | None) -> None:
    """Have `hook` called when the endpoint stops answering."""
    _STATE.outage_hook = hook


def check() -> None:
    """Ask the endpoint for something short. `EmbeddingsUnavailableError` while
    it is down."""
    settings = get_settings()
    try:
        _embed(["ok"], settings, QUERY_TIMEOUT_SECONDS)
    except EmbeddingsRejectedError:
        # An answer all the same.
        _report_recovery(settings.cerebrum_embeddings_url or "")


def model_id() -> str:
    """Names the model, and its dimension once an answer has shown it:
    recorded with every stored vector, so a different model (or a model
    changing width) re-embeds the notes."""
    name = get_settings().cerebrum_embeddings_model
    dimension = _STATE.dimension
    return name if dimension is None else f"{name}/{dimension}"


def passage_text(
    title: str, description: str | None, body: str, prefix: str | None = None
) -> str:
    """What the model reads for a note: the passage prefix, the title, the
    description, then the opening of the body, cut to `MAX_PASSAGE_CHARS`."""
    if prefix is None:
        prefix = get_settings().cerebrum_embeddings_passage_prefix
    parts = [title.strip()]
    if description and description.strip():
        parts.append(description.strip())
    parts.append(body.strip())
    text = "\n".join(part for part in parts if part)
    return prefix + text[:MAX_PASSAGE_CHARS]


def embed_passages(notes: Sequence[tuple[str, str | None, str]]) -> list[Vector]:
    """One unit-length vector per `(title, description, body)`, in order.
    Sent in batches of `BATCH_SIZE`; if any batch fails, the call fails."""
    settings = get_settings()
    texts = [
        passage_text(
            title, description, body, settings.cerebrum_embeddings_passage_prefix
        )
        for title, description, body in notes
    ]
    result: list[Vector] = []
    for start in range(0, len(texts), BATCH_SIZE):
        result.extend(_embed(texts[start : start + BATCH_SIZE], settings))
    return result


def embed_query(text: str) -> Vector:
    """The unit-length vector of a search query. A search is waiting, so
    the request gets `QUERY_TIMEOUT_SECONDS` at most, a recent query is
    answered from memory, and for `QUERY_RETRY_SECONDS` after a failure
    the call fails at once."""
    settings = get_settings()
    url = settings.cerebrum_embeddings_url
    if url is None:
        raise EmbeddingsUnavailableError("no embeddings endpoint is configured")
    query = settings.cerebrum_embeddings_query_prefix + text.strip()
    key = (url, settings.cerebrum_embeddings_model, query)
    with _STATE.lock:
        cached = _STATE.queries.get(key)
        if cached is not None:
            _STATE.queries.move_to_end(key)
            return cached
        failed_at = _STATE.query_failed_at
        if failed_at is not None and _clock() - failed_at < QUERY_RETRY_SECONDS:
            raise EmbeddingsUnavailableError("the endpoint failed a moment ago")
    timeout = min(settings.cerebrum_embeddings_timeout_seconds, QUERY_TIMEOUT_SECONDS)
    try:
        vector = _embed([query], settings, timeout)[0]
    except EmbeddingsRejectedError:
        raise
    except EmbeddingsUnavailableError:
        with _STATE.lock:
            _STATE.query_failed_at = _clock()
        raise
    with _STATE.lock:
        _STATE.queries[key] = vector
        while len(_STATE.queries) > QUERY_CACHE_SIZE:
            _STATE.queries.popitem(last=False)
    return vector


def _embed(
    texts: list[str], settings: Settings, timeout: float | None = None
) -> list[Vector]:
    url = settings.cerebrum_embeddings_url
    if url is None:
        raise EmbeddingsUnavailableError("no embeddings endpoint is configured")
    try:
        vectors = _request(url, texts, settings, timeout)
    except EmbeddingsRejectedError:
        raise
    except EmbeddingsUnavailableError as error:
        _report_outage(url, error)
        raise
    _report_recovery(url)
    with _STATE.lock:
        _STATE.dimension = len(vectors[0])
    return vectors


def _request(
    url: str, texts: list[str], settings: Settings, timeout: float | None = None
) -> list[Vector]:
    headers = {"Accept": "application/json"}
    if settings.cerebrum_embeddings_api_key is not None:
        key = settings.cerebrum_embeddings_api_key.get_secret_value()
        headers["Authorization"] = f"Bearer {key}"
    body = {
        "model": settings.cerebrum_embeddings_model,
        "input": texts,
        "encoding_format": "float",
    }
    try:
        with httpx2.Client(
            timeout=timeout or settings.cerebrum_embeddings_timeout_seconds,
            transport=_STATE.transport,
        ) as client:
            response = client.post(f"{url}/v1/embeddings", json=body, headers=headers)
    except httpx2.HTTPError as error:
        raise EmbeddingsUnavailableError(f"request failed: {error!r}") from error
    if response.status_code in _REJECTED_STATUSES:
        raise EmbeddingsRejectedError(f"answered HTTP {response.status_code}")
    if response.status_code == 500:
        raise EmbeddingsServerError("answered HTTP 500")
    if not response.is_success:
        raise EmbeddingsUnavailableError(f"answered HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as error:
        raise EmbeddingsUnavailableError("answer is not JSON") from error
    return _parse(payload, len(texts))


def _parse(payload: Any, expected: int) -> list[Vector]:
    """The vectors of an OpenAI-style answer, in input order, each scaled to
    unit length."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != expected:
        raise EmbeddingsUnavailableError(
            f"answer does not hold {expected} embedding(s)"
        )
    items = [item for item in data if isinstance(item, dict)]
    if len(items) != expected:
        raise EmbeddingsUnavailableError("answer holds malformed embeddings")
    if all(isinstance(item.get("index"), int) for item in items):
        items.sort(key=lambda item: item["index"])
    vectors = [_unit_vector(item.get("embedding")) for item in items]
    if len({len(vector) for vector in vectors}) != 1:
        raise EmbeddingsUnavailableError("answer mixes vector lengths")
    return vectors


def _unit_vector(raw: Any) -> Vector:
    if not isinstance(raw, list) or not raw:
        raise EmbeddingsUnavailableError("an embedding is not a list of numbers")
    try:
        values = [float(value) for value in raw if not isinstance(value, bool)]
    except (TypeError, ValueError) as error:
        raise EmbeddingsUnavailableError("an embedding holds non-numbers") from error
    if len(values) != len(raw):
        raise EmbeddingsUnavailableError("an embedding holds non-numbers")
    norm = math.sqrt(sum(value * value for value in values))
    if not math.isfinite(norm) or norm == 0:
        raise EmbeddingsUnavailableError("an embedding has no usable length")
    return array("f", (value / norm for value in values))


def _report_outage(url: str, error: EmbeddingsUnavailableError) -> None:
    with _STATE.lock:
        first = not _STATE.outage_logged
        _STATE.outage_logged = True
    if first:
        logger.warning(
            "Embeddings endpoint %s is not usable (%s); search by meaning is "
            "off until it answers again",
            _shown(url),
            error,
        )
        if (hook := _STATE.outage_hook) is not None:
            hook()


def _report_recovery(url: str) -> None:
    with _STATE.lock:
        was_down = _STATE.outage_logged
        _STATE.outage_logged = False
        _STATE.query_failed_at = None
    if was_down:
        logger.info("Embeddings endpoint %s is available again", _shown(url))


def _shown(url: str) -> str:
    """`url` fit for a log line: without a `user:password@` in it."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))
