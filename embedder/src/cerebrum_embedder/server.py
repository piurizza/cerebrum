"""The HTTP side: `POST /v1/embeddings` in OpenAI's shape and `GET /health`.

Standard library only (`http.server`). Requests are validated before any
text reaches the model: malformed JSON or fields answer 400, a body, batch or
text over its limit answers 413.
"""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

from cerebrum_embedder.engine import Embedding

logger = logging.getLogger(__name__)

# Most texts in one request, longest text (characters) and largest body
# (bytes). The notes server sends at most 8 texts of 4,000 characters; these
# leave room for other clients.
MAX_BATCH = 64
MAX_TEXT_CHARS = 20_000
MAX_BODY_BYTES = 2 * 1024 * 1024
# Seconds a client may take to send its request: a stalled connection
# frees its thread.
REQUEST_TIMEOUT_SECONDS = 30


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[Embedding]: ...


def parse_request(body: bytes) -> list[str]:
    """The texts of an embeddings request. `input` is a string or a
    non-empty list of strings; `model` (any string) is accepted and ignored,
    `encoding_format` must be `float` when given."""
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError) as error:
        raise RequestError(HTTPStatus.BAD_REQUEST, "body is not valid JSON") from error
    if not isinstance(payload, dict):
        raise RequestError(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
    if "model" in payload and not isinstance(payload["model"], str):
        raise RequestError(HTTPStatus.BAD_REQUEST, "model must be a string")
    if payload.get("encoding_format", "float") != "float":
        raise RequestError(
            HTTPStatus.BAD_REQUEST, 'only encoding_format "float" is supported'
        )
    raw = payload.get("input")
    texts = [raw] if isinstance(raw, str) else raw
    if (
        not isinstance(texts, list)
        or not texts
        or not all(isinstance(text, str) for text in texts)
    ):
        raise RequestError(
            HTTPStatus.BAD_REQUEST,
            "input must be a string or a non-empty list of strings",
        )
    if len(texts) > MAX_BATCH:
        raise RequestError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"at most {MAX_BATCH} texts per request",
        )
    if any(len(text) > MAX_TEXT_CHARS for text in texts):
        raise RequestError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"a text is longer than {MAX_TEXT_CHARS} characters",
        )
    return list(texts)


def build_response(model: str, embeddings: list[Embedding]) -> dict[str, Any]:
    tokens = sum(item.tokens for item in embeddings)
    return {
        "object": "list",
        "model": model,
        "data": [
            {"object": "embedding", "index": index, "embedding": item.vector}
            for index, item in enumerate(embeddings)
        ],
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    }


def make_server(
    host: str, port: int, engine: Embedder, model: str, dimensions: int
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_TIMEOUT_SECONDS
        server_version = "cerebrum-embedder"

        def do_GET(self) -> None:  # pylint: disable=invalid-name
            if self.path == "/health":
                self._send(
                    HTTPStatus.OK,
                    {"status": "ok", "model": model, "dimensions": dimensions},
                )
            else:
                self._send_error(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:  # pylint: disable=invalid-name
            if self.path != "/v1/embeddings":
                self._send_error(HTTPStatus.NOT_FOUND, "not found")
                return
            try:
                texts = parse_request(self._read_body())
            except RequestError as error:
                self._send_error(error.status, error.message)
                return
            try:
                embeddings = engine.embed(texts)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("embedding failed")
                self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "embedding failed")
                return
            self._send(HTTPStatus.OK, build_response(model, embeddings))

        def _read_body(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError as error:
                raise RequestError(
                    HTTPStatus.BAD_REQUEST, "Content-Length is required"
                ) from error
            if length < 0:
                raise RequestError(HTTPStatus.BAD_REQUEST, "bad Content-Length")
            if length > MAX_BODY_BYTES:
                # The body is not read; the connection closes after the answer.
                self.close_connection = True
                raise RequestError(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large"
                )
            return self.rfile.read(length)

        def _send_error(self, status: HTTPStatus, message: str) -> None:
            self._send(status, {"error": {"message": message, "type": status.phrase}})

        def _send(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002  # pylint: disable=redefined-builtin
            logger.info("%s %s", self.address_string(), format % args)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
