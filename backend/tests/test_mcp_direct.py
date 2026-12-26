"""`mcp/direct.py`: a plain tool call is answered without the library's session
machinery, and exactly as the library would."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.mcp import direct
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    issue_test_access_token,
    mcp_test_client,
)

_ADDRESS = "/api/mcp/"


@pytest.fixture
def signed_in(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    (vault / "team-plan.md").write_text(
        "---\ntitle: Ünser plan\ntags: [work]\n---\nkeyword \u2028 text\n",
        encoding="utf-8",
    )
    (vault / "other.md").write_text("# Other\n\nkeyword [[team-plan]]\n")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({**MCP_HEADERS, "Authorization": f"Bearer {token}"})
        yield client


def _call(name: object, arguments: object = None, **more: object) -> dict[str, Any]:
    params = {"name": name, "arguments": arguments, **more}
    return {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {key: value for key, value in params.items() if value is not None},
    }


def _through_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(direct, "_plain_call", lambda _body: None)


def _taken_directly(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each request that may be a plain call was one."""
    taken: list[bool] = []
    plain = direct._plain_call  # noqa: SLF001  # pylint: disable=protected-access

    def noting(body: bytes) -> dict[str, Any] | None:
        call = plain(body)
        taken.append(call is not None)
        return call

    monkeypatch.setattr(direct, "_plain_call", noting)
    return taken


@pytest.mark.parametrize(
    "request_",
    [
        _call("search-notes", {"query": "keyword"}),
        _call("search-notes", {"query": "keywrod"}),
        _call("search-notes", {"query": "nothinglikeit"}),
        _call("get-note", {"path": "team-plan.md"}),
        _call("get-note", {"path": "team-plan.md"}, _meta={"progressToken": 3}),
        _call("list-notes"),
        _call("get-backlinks", {"path": "team-plan.md"}),
        _call("get-graph", {}),
        # What is refused is refused in the same words.
        _call("get-note", {"path": "missing.md"}),
        _call("get-note", {"path": "../outside.md"}),
        _call("get-note", {"paht": "team-plan.md"}),
        _call("get-note", {"path": 3}),
        _call("edit-note", {"path": "other.md", "old_text": "no", "new_text": "x"}),
        _call("no-such-tool", {}),
        {**_call("get-note", {"path": "other.md"}), "id": "a-text"},
    ],
    ids=lambda request_: json.dumps(request_["params"])[:60],
)
def test_the_answer_is_the_librarys(
    request_: dict[str, Any], signed_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        taken = _taken_directly(patch)
        ours = signed_in.post(_ADDRESS, json=request_)
        assert taken == [True]
    _through_the_library(monkeypatch)
    theirs = signed_in.post(_ADDRESS, json=request_)
    assert ours.json() == theirs.json()
    assert ours.status_code == theirs.status_code == 200
    assert ours.headers["content-type"] == theirs.headers["content-type"]


@pytest.mark.parametrize(
    "request_",
    [
        INITIALIZE_PAYLOAD,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {**_call("get-note", {"path": "other.md"}), "jsonrpc": "1.0"},
        {**_call("get-note", {"path": "other.md"}), "id": None},
        {**_call("get-note", {"path": "other.md"}), "id": True},
        {**_call("get-note", {"path": "other.md"}), "params": []},
        _call(5, {}),
        _call("get-note", ["other.md"]),
        _call("get-note", {"path": "other.md"}, task={"ttl": 5}),
        _call("get-note", {"path": "other.md"}, _meta={"progressToken": None}),
        _call("get-note", {"path": "other.md"}, _meta={"progressToken": [1]}),
        [_call("get-note", {"path": "other.md"})],
    ],
    ids=lambda request_: json.dumps(request_)[:60],
)
def test_anything_else_is_left_to_the_library(
    request_: Any, signed_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = _taken_directly(monkeypatch)
    answer = signed_in.post(_ADDRESS, json=request_)
    assert taken == [False]
    # It got the body, though that had been read.
    assert "Parse error" not in answer.text
    assert answer.status_code in (200, 202, 400)


def test_a_body_that_is_not_json_is_refused(signed_in: TestClient) -> None:
    headers = {"Content-Type": "application/json"}
    answer = signed_in.post(_ADDRESS, content=b"{nope", headers=headers)
    assert answer.status_code == 400
    assert "Parse error" in answer.text


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": ""}, 401),
        ({"Accept": "text/html"}, 406),
        ({"Content-Type": "text/plain"}, 400),
        ({"MCP-Protocol-Version": "1999-01-01"}, 400),
    ],
)
def test_wrong_headers_never_reach_a_tool(
    headers: dict[str, str],
    status: int,
    signed_in: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taken = _taken_directly(monkeypatch)
    content = json.dumps(_call("get-note", {"path": "other.md"}))
    sent = {"Content-Type": "application/json", **headers}
    answer = signed_in.post(_ADDRESS, content=content, headers=sent)
    assert answer.status_code == status
    assert not taken


def test_a_body_over_the_limit_is_refused(
    signed_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = _taken_directly(monkeypatch)
    content = "x" * (4 * 1024 * 1024)
    call = _call("create-note", {"path": "big.md", "content": content})
    assert signed_in.post(_ADDRESS, json=call).status_code == 413
    assert not taken


def test_a_client_goes_on_with_the_session_of_before_a_restart(
    signed_in: TestClient,
) -> None:
    begun = signed_in.post(_ADDRESS, json=INITIALIZE_PAYLOAD)
    assert "mcp-session-id" not in begun.headers
    headers = {"Mcp-Session-Id": "of-an-older-server"}
    for request_ in (
        _call("get-note", {"path": "other.md"}),
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    ):
        answer = signed_in.post(_ADDRESS, json=request_, headers=headers)
        assert "result" in answer.json()


def test_a_read_only_token_still_writes_nothing(
    signed_in: TestClient, vault: Path
) -> None:
    made = signed_in.post("/api/tokens", json={"name": "reader", "read_only": True})
    headers = {"Authorization": f"Bearer {made.json()['token']}"}
    call = _call("create-note", {"path": "new.md", "content": "x"})
    answer = signed_in.post(_ADDRESS, json=call, headers=headers).json()
    assert answer["result"]["isError"] is True
    assert not (vault / "new.md").exists()


def test_calls_at_the_same_time_keep_their_own_caller(
    signed_in: TestClient, vault: Path
) -> None:
    tokens = [
        signed_in.post(
            "/api/tokens", json={"name": f"t{i}", "read_only": bool(i % 2)}
        ).json()["token"]
        for i in range(4)
    ]

    def create(i: int) -> bool:
        call = _call("create-note", {"path": f"made-{i}.md", "content": "x"})
        headers = {"Authorization": f"Bearer {tokens[i % 4]}"}
        answer = signed_in.post(_ADDRESS, json={**call, "id": i}, headers=headers)
        assert answer.json()["id"] == i
        return bool(answer.json()["result"]["isError"])

    with ThreadPoolExecutor(8) as pool:
        refused = list(pool.map(create, range(24)))
    assert refused == [bool(i % 2) for i in range(24)]
    assert len(list(vault.glob("made-*.md"))) == 12


def test_a_refused_call_is_still_logged(
    signed_in: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="cerebrum.mcp.context"):
        signed_in.post(_ADDRESS, json=_call("get-note", {"path": "missing.md"}))
    assert "refused get-note to mcp-test-user" in caplog.text


def test_a_failure_of_the_server_is_logged_and_not_told(
    signed_in: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*_args: object, **_options: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr("fastmcp.FastMCP.call_tool", broken)
    answer = signed_in.post(_ADDRESS, json=_call("list-notes", {}))
    assert answer.json()["error"] == {
        "code": -32603,
        "message": "Internal server error",
    }
    assert "secret detail" not in answer.text
    assert "secret detail" in caplog.text
