"""Request validation and the HTTP shapes, with a fake engine: no model."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from http import HTTPStatus

import pytest

from cerebrum_embedder import server
from cerebrum_embedder.engine import MODEL_NAME, Embedding
from cerebrum_embedder.server import RequestError, parse_request


class FakeEngine:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.fail = False

    def embed(self, texts: list[str]) -> list[Embedding]:
        self.calls.append(texts)
        if self.fail:
            raise RuntimeError("model exploded")
        return [Embedding([0.6, 0.8], len(text.split()) + 2) for text in texts]


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def address(engine: FakeEngine) -> Iterator[tuple[str, int]]:
    httpd = server.make_server("127.0.0.1", 0, engine, MODEL_NAME, 2)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield "127.0.0.1", httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)


def _call(
    address: tuple[str, int],
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    connection = http.client.HTTPConnection(*address, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _post(address: tuple[str, int], payload: object) -> tuple[int, dict[str, object]]:
    return _call(
        address,
        "POST",
        "/v1/embeddings",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )


# --- parse_request ---------------------------------------------------------


def test_a_string_input_is_one_text() -> None:
    assert parse_request(b'{"input": "ciao"}') == ["ciao"]


def test_a_list_input_keeps_its_order() -> None:
    assert parse_request(b'{"model": "x", "input": ["a", "b"]}') == ["a", "b"]


def test_the_float_encoding_is_accepted() -> None:
    assert parse_request(b'{"input": "a", "encoding_format": "float"}') == ["a"]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'"just a string"',
        b"{}",
        b'{"input": null}',
        b'{"input": []}',
        b'{"input": 5}',
        b'{"input": ["a", 5]}',
        b'{"input": [["a"]]}',
        b'{"input": [1, 2, 3]}',
        b'{"input": "a", "model": 5}',
        b'{"input": "a", "encoding_format": "base64"}',
    ],
)
def test_malformed_requests_are_a_400(body: bytes) -> None:
    with pytest.raises(RequestError) as caught:
        parse_request(body)
    assert caught.value.status == HTTPStatus.BAD_REQUEST


def test_too_many_texts_is_a_413() -> None:
    body = json.dumps({"input": ["a"] * (server.MAX_BATCH + 1)}).encode()
    with pytest.raises(RequestError) as caught:
        parse_request(body)
    assert caught.value.status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert len(parse_request(json.dumps({"input": ["a"] * server.MAX_BATCH}).encode()))


def test_a_text_that_is_too_long_is_a_413() -> None:
    body = json.dumps({"input": "x" * (server.MAX_TEXT_CHARS + 1)}).encode()
    with pytest.raises(RequestError) as caught:
        parse_request(body)
    assert caught.value.status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert parse_request(json.dumps({"input": "x" * server.MAX_TEXT_CHARS}).encode())


# --- over HTTP ---------------------------------------------------------------


def test_health_reports_the_model(address: tuple[str, int]) -> None:
    status, body = _call(address, "GET", "/health")
    assert status == 200
    assert body == {"status": "ok", "model": MODEL_NAME, "dimensions": 2}


def test_embeddings_answer_in_openai_shape(
    address: tuple[str, int], engine: FakeEngine
) -> None:
    status, body = _post(address, {"model": "any", "input": ["uno due", "tre"]})
    assert status == 200
    assert body["object"] == "list"
    assert body["model"] == MODEL_NAME
    data = body["data"]
    assert isinstance(data, list)
    assert [item["index"] for item in data] == [0, 1]
    assert all(item["object"] == "embedding" for item in data)
    assert data[0]["embedding"] == [0.6, 0.8]
    assert body["usage"] == {"prompt_tokens": 7, "total_tokens": 7}
    assert engine.calls == [["uno due", "tre"]]


def test_a_string_input_answers_one_embedding(address: tuple[str, int]) -> None:
    status, body = _post(address, {"input": "ciao"})
    assert status == 200
    assert isinstance(body["data"], list) and len(body["data"]) == 1


def test_malformed_json_over_http_is_a_400_and_never_reaches_the_model(
    address: tuple[str, int], engine: FakeEngine
) -> None:
    status, body = _call(address, "POST", "/v1/embeddings", b"{oops", {})
    assert status == 400
    assert "error" in body
    assert not engine.calls


def test_a_missing_content_length_is_a_400(address: tuple[str, int]) -> None:
    connection = http.client.HTTPConnection(*address, timeout=10)
    try:
        connection.putrequest("POST", "/v1/embeddings")
        connection.endheaders()
        response = connection.getresponse()
        assert response.status == 400
    finally:
        connection.close()


def test_an_oversized_body_is_a_413_without_being_read(
    address: tuple[str, int], engine: FakeEngine
) -> None:
    connection = http.client.HTTPConnection(*address, timeout=10)
    try:
        connection.putrequest("POST", "/v1/embeddings")
        connection.putheader("Content-Length", str(server.MAX_BODY_BYTES + 1))
        connection.endheaders()
        response = connection.getresponse()
        assert response.status == 413
    finally:
        connection.close()
    assert not engine.calls


def test_too_many_texts_over_http_is_a_413(address: tuple[str, int]) -> None:
    status, _ = _post(address, {"input": ["a"] * (server.MAX_BATCH + 1)})
    assert status == 413


def test_unknown_paths_are_a_404(address: tuple[str, int]) -> None:
    assert _call(address, "GET", "/nope")[0] == 404
    assert _call(address, "POST", "/v1/other", b"{}", {})[0] == 404


def test_an_engine_failure_is_a_500_and_the_server_keeps_serving(
    address: tuple[str, int], engine: FakeEngine
) -> None:
    engine.fail = True
    status, body = _post(address, {"input": "a"})
    assert status == 500
    assert "model exploded" not in json.dumps(body)
    engine.fail = False
    assert _post(address, {"input": "a"})[0] == 200
