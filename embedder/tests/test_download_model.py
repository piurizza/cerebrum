"""The download script checks every file against the pin's checksum."""

from __future__ import annotations

import hashlib
import importlib.util
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from conftest import ROOT


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "download_model", ROOT / "scripts" / "download_model.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _entry(source: Path, sha256: str) -> dict[str, str]:
    return {"name": "file.bin", "url": source.as_uri(), "sha256": sha256}


BODY = bytes(range(256)) * 400  # 102,400 bytes


@dataclass
class Plan:
    """What the fake server does, and what it saw."""

    body: bytes = BODY
    # Answer the first request with the header for the whole body but send
    # only this many bytes, then hang up (a dropped connection).
    drop_first_after: int | None = None
    # ... or send only this many bytes and end the body cleanly (no
    # Content-Length, so the client sees a normal end of file).
    end_first_after: int | None = None
    honor_range: bool = True
    ranges: list[str | None] = field(default_factory=list)


def _handler(plan: Plan) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:  # pylint: disable=invalid-name
            requested = self.headers.get("Range")
            plan.ranges.append(requested)
            first = len(plan.ranges) == 1
            body = plan.body
            start = 0
            if requested and plan.honor_range:
                start = int(requested.removeprefix("bytes=").removesuffix("-"))
                if start >= len(body):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(body)}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}"
                )
            else:
                self.send_response(200)
            payload = body[start:]
            cut = None
            if first and plan.drop_first_after is not None:
                cut = plan.drop_first_after
            if first and plan.end_first_after is not None:
                cut = plan.end_first_after
            if plan.end_first_after is None or not first:
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload if cut is None else payload[:cut])

    return Handler


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    # The retry back-off is for real networks.
    monkeypatch.setattr("time.sleep", lambda _seconds: None)


@pytest.fixture
def serve() -> Iterator[Any]:
    """Start the fake server for a `Plan`; returns the URL."""
    servers: list[ThreadingHTTPServer] = []

    def start(plan: Plan) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(plan))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/file.bin"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _http_entry(url: str, body: bytes = BODY) -> dict[str, Any]:
    return {
        "name": "file.bin",
        "url": url,
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
    }


def test_download_checks_the_checksum(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"model bytes")
    good = script.sha256_of(source)
    target = tmp_path / "out"
    target.mkdir()

    script.download_file(_entry(source, good), target)
    assert (target / "file.bin").read_bytes() == b"model bytes"

    # Already present with the right checksum: not fetched again.
    source.write_bytes(b"changed upstream")
    script.download_file(_entry(source, good), target)
    assert (target / "file.bin").read_bytes() == b"model bytes"


def test_download_rejects_a_wrong_checksum_and_keeps_nothing(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"tampered")
    target = tmp_path / "out"
    target.mkdir()
    with pytest.raises(SystemExit, match="does not match"):
        script.download_file(_entry(source, "0" * 64), target)
    assert not list(target.iterdir())


def test_a_partial_download_is_continued(tmp_path: Path) -> None:
    script = _load()
    source = tmp_path / "source.bin"
    source.write_bytes(b"0123456789" * 1000)
    target = tmp_path / "out"
    target.mkdir()
    # file:// URLs ignore Range and send everything, which must still end in
    # a good file rather than a doubled one.
    (target / "file.bin.part").write_bytes(b"01234")
    script.download_file(_entry(source, script.sha256_of(source)), target)
    assert (target / "file.bin").read_bytes() == source.read_bytes()
    assert not (target / "file.bin.part").exists()


def test_a_dropped_connection_is_resumed_with_a_range_request(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    plan = Plan(drop_first_after=30_000)
    url = serve(plan)
    script.download_file(_http_entry(url), tmp_path)
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert not (tmp_path / "file.bin.part").exists()
    # The second request asked only for what was missing.
    assert plan.ranges == [None, "bytes=30000-"]


def test_a_body_that_ends_short_is_resumed_too(tmp_path: Path, serve: Any) -> None:
    script = _load()
    plan = Plan(end_first_after=50_000)
    url = serve(plan)
    script.download_file(_http_entry(url), tmp_path)
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert plan.ranges == [None, "bytes=50000-"]


def test_a_leftover_partial_file_is_continued(tmp_path: Path, serve: Any) -> None:
    script = _load()
    (tmp_path / "file.bin.part").write_bytes(BODY[:1234])
    plan = Plan()
    script.download_file(_http_entry(serve(plan)), tmp_path)
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert plan.ranges == ["bytes=1234-"]


def test_a_server_that_ignores_range_restarts_cleanly(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    (tmp_path / "file.bin.part").write_bytes(BODY[:5000])
    plan = Plan(honor_range=False)
    script.download_file(_http_entry(serve(plan)), tmp_path)
    # Not the prefix twice: the 200 replaced the partial file.
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert plan.ranges == ["bytes=5000-"]


def test_a_drop_with_a_server_that_ignores_range_still_finishes(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    plan = Plan(drop_first_after=20_000, honor_range=False)
    script.download_file(_http_entry(serve(plan)), tmp_path)
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert len(plan.ranges) == 2


def test_a_partial_file_longer_than_the_source_restarts(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    (tmp_path / "file.bin.part").write_bytes(BODY + b"extra")
    plan = Plan()
    script.download_file(_http_entry(serve(plan)), tmp_path)
    assert (tmp_path / "file.bin").read_bytes() == BODY
    assert plan.ranges == [f"bytes={len(BODY) + 5}-", None]


def test_a_wrong_checksum_still_fails_after_a_resume(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    entry = _http_entry(serve(Plan(drop_first_after=10_000)))
    entry["sha256"] = "0" * 64
    with pytest.raises(SystemExit):
        script.download_file(entry, tmp_path)
    assert not list(tmp_path.iterdir())


def test_a_whole_file_with_the_wrong_checksum_is_not_retried(
    tmp_path: Path, serve: Any
) -> None:
    script = _load()
    plan = Plan()
    entry = _http_entry(serve(plan))
    entry["sha256"] = "0" * 64
    with pytest.raises(SystemExit, match="does not match"):
        script.download_file(entry, tmp_path)
    assert len(plan.ranges) == 1
    assert not list(tmp_path.iterdir())


def test_a_source_that_never_answers_ends_in_a_clear_failure(tmp_path: Path) -> None:
    script = _load()
    entry = {
        "name": "file.bin",
        "url": (tmp_path / "absent.bin").as_uri(),
        "sha256": "0" * 64,
    }
    # file:// has no status codes; this only has to end, not hang or loop.
    with pytest.raises(SystemExit, match="could not download"):
        script.download_file(entry, tmp_path)
    assert not list(tmp_path.iterdir())
