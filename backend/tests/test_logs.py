"""What the server's log says of requests and refused tool calls."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from starlette.responses import PlainTextResponse
from starlette.types import Receive, Scope, Send

from cerebrum.request_log import RememberClient, log_clients, name_client
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    call_tool_over_http,
    issue_test_access_token,
)


@pytest.fixture(name="token")
def token_fixture(client: TestClient) -> str:
    return issue_test_access_token(client)


def _refused(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "cerebrum.mcp.context"
    ]


def test_a_refused_tool_call_is_logged(
    client: TestClient, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="cerebrum"):
        asked: dict[str, object] = {"path": "no\n.md", "vault": "x" * 300}
        assert call_tool_over_http(client, token, "get-note", asked)["isError"]
        call_tool_over_http(client, token, "list-notes", {})
    (line,) = _refused(caplog)
    assert line.startswith("refused get-note to mcp-test-user (vault 'xxx")
    assert "path 'no .md'" in line
    assert "x" * 201 not in line


def test_what_a_client_sent_is_not_obeyed_by_a_terminal(
    client: TestClient, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="cerebrum"):
        for tool in ("get-note", "no\x1b[2J-tool"):
            asked: dict[str, object] = {"path": "a.md", "vault": "\x1b[2J\u202e"}
            call_tool_over_http(client, token, tool, asked)
    lines = _refused(caplog)
    assert len(lines) == 2
    assert all(line.isprintable() for line in lines)
    assert lines[1].endswith("there is no such tool")


def test_wrong_arguments_are_told_the_right_ones(
    client: TestClient, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="cerebrum"):
        answer = call_tool_over_http(client, token, "get-note", {"file": "secret"})
    assert answer["isError"]
    said = answer["content"][0]["text"]
    assert "file" in said
    assert "get-note takes: path, " in said
    assert "secret" not in "".join(_refused(caplog))


def test_no_empty_resources_or_prompts_are_announced(
    client: TestClient, token: str
) -> None:
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    answer = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers)
    assert '"tools"' in answer.text
    assert '"resources"' not in answer.text
    assert '"prompts"' not in answer.text


@pytest.mark.parametrize(
    ("header", "address"),
    [("192.0.2.7", "192.0.2.7"), ("2001:db8::7", "2001:db8::7"), (None, "testclient")],
)
def test_request_lines_have_the_person_s_address(
    header: str | None, address: str
) -> None:
    lines: list[str] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        # Uvicorn logs its line here, when the answer starts.
        args = ("172.18.0.3:5123", "GET", "/api/health", "1.1", 200)
        line = '%s - "%s %s HTTP/%s" %d'
        record = logging.LogRecord("a", logging.INFO, "", 0, line, args, None)
        assert name_client(record)
        lines.append(record.getMessage())
        await PlainTextResponse("ok")(scope, receive, send)

    headers = {} if header is None else {"X-Real-IP": header}
    TestClient(RememberClient(app)).get("/", headers=headers)
    assert lines == [f'{address} - "GET /api/health HTTP/1.1" 200']


def test_a_filter_is_added_once() -> None:
    log_clients()
    log_clients()
    assert logging.getLogger("uvicorn.access").filters.count(name_client) == 1
