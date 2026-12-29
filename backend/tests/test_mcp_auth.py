from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import mcp.types as mt
import psycopg
import pytest
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from starlette.routing import BaseRoute, Mount, Route

from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.index_file import IndexFile
from cerebrum.mcp import context
from cerebrum.mcp import server as server_module
from cerebrum.mcp.auth import _rewrite_invalid_token_response
from cerebrum.settings import get_settings
from tests.accounts_sql import run
from tests.mcp_test_support import (
    INITIALIZE_PAYLOAD,
    MCP_HEADERS,
    call_tool_over_http,
    issue_test_access_token,
    issue_test_api_token,
    mcp_test_client,
)
from tests.test_mcp_tools import _call, _mcp_server


def _mcp_mount(app: FastAPI) -> Mount:
    for route in app.routes:
        if isinstance(route, Mount) and route.path == "/api/mcp":
            return route
    raise AssertionError("expected an /api/mcp mount on the app")


def _iter_routes(routes: list[BaseRoute], prefix: str = "") -> list[tuple[str, Route]]:
    """Recursively flatten a Starlette route table into (full_path, Route)
    pairs, descending into any nested `Mount`. A future FastMCP release
    could add a privileged endpoint inside a `Mount` (this library family
    already does so for other transports, e.g. SSE) rather than a bare
    `Route` -- the R9 route-enumeration guarantee must see it too, not just
    today's single top-level route."""
    found: list[tuple[str, Route]] = []
    for route in routes:
        if isinstance(route, Mount):
            sub_routes: Any = getattr(route.app, "routes", None)
            if sub_routes:
                found.extend(_iter_routes(sub_routes, prefix + route.path))
        elif isinstance(route, Route):
            found.append((prefix + route.path, route))
    return found


def test_request_with_no_credential_is_rejected(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        response = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=MCP_HEADERS)
        assert response.status_code == 401


def test_valid_credential_accepted_and_wrong_credential_rejected(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP auth is unconditionally on: a real, live access token is
    accepted and an invalid one is rejected, both going through
    `verify_credential()` for real."""
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        good_headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
        good_response = client.post(
            "/api/mcp", json=INITIALIZE_PAYLOAD, headers=good_headers
        )
        assert good_response.status_code == 200

        bad_headers = {**MCP_HEADERS, "Authorization": "Bearer wrong"}
        bad_response = client.post(
            "/api/mcp", json=INITIALIZE_PAYLOAD, headers=bad_headers
        )
        assert bad_response.status_code == 401


def test_invalid_credential_rejection_includes_discoverability_hint(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R9: a *presented* credential that fails verification gets a
    rejection body naming where to generate a personal API token --
    `DiscoverabilityHintMiddleware` rewriting FastMCP's own hardcoded
    `RequireAuthMiddleware` message, not a bare 401. Confirmed at the HTTP
    layer, not just that `verify_token()` was called -- this is the
    response an MCP client actually receives, and FastMCP's own auth
    middleware fully owns and previously overwrote it."""
    with mcp_test_client(vault, monkeypatch) as client:
        bad_headers = {**MCP_HEADERS, "Authorization": "Bearer wrong"}
        response = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=bad_headers)

        assert response.status_code == 401
        body = response.json()
        assert body["error"] == "invalid_token"
        assert "personal API token" in body["error_description"]
        assert "settings page" in body["error_description"]
        # The rewrite must not silently disclose vault or account data --
        # only the fixed hint text is appended to FastMCP's own message.
        assert "vault" not in body["error_description"].lower()


def _no_database(*_: object, **__: object) -> None:
    raise psycopg.OperationalError("connection to 192.0.2.7 refused")


def test_no_database_is_not_a_wrong_credential(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_api_token(client)
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
        with monkeypatch.context() as away:
            away.setattr(
                cast(FastAPI, client.app).state.auth_db, "reading", _no_database
            )
            refused = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers)
        assert refused.status_code == 503
        # In this form the official client passes it on to the agent.
        said = mt.JSONRPCError.model_validate({**refused.json(), "id": 0}).error
        assert said.message == "The database doesn't answer. Try again later."
        assert "www-authenticate" not in refused.headers
        answer = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers)
        assert answer.status_code == 200


@pytest.mark.parametrize("where", ["access_vault", "record_activity"])
def test_a_call_that_loses_the_database_says_so(
    vault: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_api_token(client)
        monkeypatch.setattr(f"cerebrum.mcp.context.{where}", _no_database)
        note = {"path": "a.md", "content": "text"}
        result = call_tool_over_http(client, token, "create-note", note)
    assert result["isError"]
    (said,) = result["content"]
    assert said["text"].startswith("The database doesn't answer. Try again later.")
    assert "192.0.2.7" not in said["text"]


def test_a_refusal_is_told_when_its_log_entry_has_no_database(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_api_token(client)
        named = context._named  # pylint: disable=protected-access

        def cut(auth_db: AccountsStore, caller: Caller) -> str:
            with monkeypatch.context() as away:
                away.setattr(auth_db, "reading", _no_database)
                return named(auth_db, caller)

        monkeypatch.setattr(context, "_named", cut)
        result = call_tool_over_http(client, token, "get-note", {"path": "no.md"})
    assert "no.md" in result["content"][0]["text"]
    assert "database" not in result["content"][0]["text"]


def _invalid_token_response(reasons: list[str]) -> str:
    """The `error_description` `_rewrite_invalid_token_response` gives a
    FastMCP `invalid_token` 401, for the refusal `reasons`."""
    body = json.dumps(
        {"error": "invalid_token", "error_description": "Authentication failed."}
    ).encode()
    start = {"type": "http.response.start", "status": 401, "headers": []}
    message = {"type": "http.response.body", "body": body}
    _, rewritten = _rewrite_invalid_token_response(start, message, reasons)  # type: ignore[arg-type]
    return str(json.loads(rewritten["body"])["error_description"])


def test_a_refusal_with_a_reason_names_it_and_drops_the_token_hint() -> None:
    plain = _invalid_token_response([])
    with_reason = _invalid_token_response(["The agent is stopped"])
    with_full_stop = _invalid_token_response(["The agent is stopped."])

    assert "personal API token" in plain
    assert with_reason == "Authentication failed. The agent is stopped."
    assert with_full_stop == with_reason


def test_missing_credential_rejection_stays_rfc_6750_compliant(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The no-`Authorization`-header case is deliberately NOT rewritten:
    RFC 6750 §3.1 forbids an `error` attribute on this specific response
    shape (it exists so an MCP client can tell "no credential presented
    yet" apart from "credential rejected" during OAuth discovery), and
    `DiscoverabilityHintMiddleware` only touches the `invalid_token` shape
    -- this pins that the empty-body response is untouched, not silently
    broken by the rewrite."""
    with mcp_test_client(vault, monkeypatch) as client:
        response = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=MCP_HEADERS)

        assert response.status_code == 401
        assert response.content == b""


def test_personal_api_token_authenticates_through_the_live_mcp_mount(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Personal API tokens are the credential this feature is meant to make
    MCP clients use day-to-day (R6/R9), but every other MCP test in this
    file authenticates with a session JWT via `issue_test_access_token()`.
    `SharedFunctionTokenVerifier` has no credential-type branching of its
    own -- both shapes flow through the identical `verify_credential()`
    call -- but this proves the PAT shape specifically against the real
    `/api/mcp` POST, not just unit-level in `test_auth.py`."""
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_api_token(client)
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
        response = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers)
        assert response.status_code == 200


def test_deactivated_accounts_open_connection_rejected_on_next_call(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercises the "no caching" behavior of `TokenVerifier.verify_token()`
    (FastMCP calls it fresh on every request): a token issued while the
    account was active is accepted, then rejected on the very next call
    once that account is deactivated -- even though the JWT itself hasn't
    expired and the client never reconnected."""
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}

        first_response = client.post(
            "/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers
        )
        assert first_response.status_code == 200

        auth_db: AccountsStore = client.app.state.auth_db
        with auth_db.writing() as conn:
            conn.execute("UPDATE users SET is_active = false")

        second_response = client.post(
            "/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers
        )
        assert second_response.status_code == 401


def test_a_sync_tool_sees_the_callers_token_over_http(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`resolve_vault` takes the caller's account from
    `get_access_token()`. The tools are plain sync functions, which
    FastMCP runs in a worker thread: this proves the token still reaches
    them through the mounted HTTP app, as the account's own id."""
    real_register = server_module.register_graph_tools

    def register_with_probe(mcp: FastMCP, app: FastAPI) -> None:
        real_register(mcp, app)

        @mcp.tool(name="whoami-probe")
        def whoami_probe() -> str:
            token = get_access_token()
            return token.client_id if token is not None else "<no token>"

    monkeypatch.setattr(server_module, "register_graph_tools", register_with_probe)
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        auth_db: AccountsStore = client.app.state.auth_db
        user_id = run(
            auth_db, "SELECT id FROM users WHERE username = 'mcp-test-user'"
        ).fetchone()["id"]

        result = call_tool_over_http(client, token, "whoami-probe", {})

    assert result["structuredContent"] == {"result": str(user_id)}


def test_a_read_only_token_reads_but_cannot_write_over_http(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AE3 over the mounted MCP app: the token's read-only flag travels in
    its claims to every tool call. The write tools stay listed and refuse
    per call."""
    note = "---\ntitle: Plan\n---\nplanword\n\n- [ ] ship it\n"
    (vault / "plan.md").write_text(note, encoding="utf-8")
    with mcp_test_client(vault, monkeypatch) as client:
        session = issue_test_access_token(client)
        minted = client.post(
            "/api/tokens",
            json={"name": "assistant", "read_only": True},
            headers={"Authorization": f"Bearer {session}"},
        )
        assert minted.status_code == 201, minted.text
        token = str(minted.json()["token"])

        found = call_tool_over_http(
            client, token, "search-notes", {"query": "planword"}
        )
        created = call_tool_over_http(
            client, token, "create-note", {"path": "new.md", "content": "x"}
        )
        listed = call_tool_over_http(client, token, "list-tasks", {})
        [task] = listed["structuredContent"]["tasks"]
        ticked = call_tool_over_http(
            client,
            token,
            "set-task-done",
            {
                "path": task["path"],
                "line": task["line"],
                "text": task["text"],
                "done": True,
            },
        )

    assert not found.get("isError")
    assert [hit["path"] for hit in found["structuredContent"]["result"]] == ["plan.md"]
    for refused in (created, ticked):
        assert refused["isError"] is True
        assert refused["content"][0]["text"] == (
            "This token is read-only: it can only read notes; nothing was written"
        )
    assert not (vault / "new.md").exists()
    assert (vault / "plan.md").read_text(encoding="utf-8") == note


def test_a_tool_call_with_no_token_is_refused(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over HTTP a call without a token never reaches a tool (the 401s
    above). A tool still refuses to pick a vault for a call that carries
    no account, rather than falling back to the main vault."""
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    try:
        result = _call(_mcp_server(db), "list-notes", {}, raise_on_error=False)
    finally:
        get_settings.cache_clear()

    assert result.is_error
    assert result.content[0].text == "Not authenticated"


def test_route_enumeration_every_mcp_route_rejects_unauthenticated_request(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R9: verified by walking the actual mounted ASGI route table at test
    time, not a hand-maintained list of known endpoints -- motivated by
    CVE-2026-33032 ("MCPwn"), where a second endpoint serving the same
    privileged tools bypassed auth via an allowlist that defaulted open.
    Must be re-run whenever the FastMCP dependency version changes."""
    with mcp_test_client(vault, monkeypatch) as client:
        mount = _mcp_mount(client.app)
        mcp_routes = _iter_routes(mount.app.routes)
        assert mcp_routes, "expected at least one route on the MCP mount"

        for full_path, _route in mcp_routes:
            suffix = "" if full_path == "/" else full_path
            response = client.post(
                f"/api/mcp{suffix}",
                json=INITIALIZE_PAYLOAD,
                headers=MCP_HEADERS,
            )
            assert response.status_code == 401, (
                f"route {full_path!r} did not reject an unauthenticated request"
            )
