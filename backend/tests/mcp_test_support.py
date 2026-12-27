from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import FastMCP

from cerebrum.auth_db import AccountsStore
from cerebrum.index.db import connect
from cerebrum.index.indexer import PendingRenameCache, rebuild_index
from cerebrum.main import create_app
from cerebrum.mcp.server import create_mcp_server
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime
from tests.accounts_sql import run
from tests.postgres_support import connect_accounts

INITIALIZE_PAYLOAD = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test-client", "version": "1.0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}

# Matches `mcp_test_client()`'s own `AUTH_SETUP_TOKEN` env var below.
_SETUP_TOKEN = "y" * 32
_PASSWORD = "correct horse battery staple"


def set_test_app_env(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the next `create_app()` at `vault`, with `get_settings()`'s
    cache cleared; the caller clears it again when done."""
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    # See conftest.py's `client` fixture -- these two are required
    # settings with no default, so app construction fails without them.
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    get_settings.cache_clear()


@contextmanager
def mcp_test_client(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """Build a `create_app()` instance pointed at `vault`, wrapped in a
    `TestClient`, with `get_settings()`'s cache cleared on both sides --
    shared by `test_mcp_mount.py` and `test_mcp_auth.py`, which otherwise
    repeat this same setup for each of the app-level MCP request tests.
    Yields once every vault's startup indexing has ended (KTD12)."""
    set_test_app_env(vault, monkeypatch)
    try:
        app = create_app()
        with TestClient(app) as client:
            wait_for_indexing(client)
            yield client
    finally:
        get_settings.cache_clear()


async def indexing_settled(app: FastAPI) -> None:
    """Return once no vault's index build is running (KTD12): every vault
    has left `indexing`, and a vault that started `ready` has finished its
    background rescan and started its watcher. Startup indexes in the
    background, so tests that expect the index to reflect the folder await
    this rather than sleep."""
    while True:
        running = [
            runtime.index_task
            for runtime in app.state.vaults.values()
            if runtime.index_task is not None and not runtime.index_task.done()
        ]
        if not running:
            return
        await asyncio.gather(*running, return_exceptions=True)


def wait_for_indexing(client: TestClient) -> None:
    """`indexing_settled` for an app a started `TestClient` runs, awaited
    on the app's own event loop."""
    assert client.portal is not None, "the TestClient is not started"
    client.portal.call(indexing_settled, cast(FastAPI, client.app))


def issue_test_access_token(
    client: TestClient, username: str = "mcp-test-user", password: str = _PASSWORD
) -> str:
    """Register and log in for real, returning a live access-token JWT to
    send as `Authorization: Bearer <token>` -- real end-to-end credential
    issuance now that `verify_credential()` performs real JWT
    verification and MCP auth is unconditionally on.

    `mcp_test_client()` reuses the same `vault` (and therefore the same
    persisted `auth.sqlite3`) across repeated `create_app()` calls within
    one test -- see `test_mcp_mount.py`'s state-leakage test -- so a
    second call would otherwise fail: `_SETUP_TOKEN` only bootstraps the
    very first account in a given `auth.sqlite3`, and `register_account()`
    validates the token *before* checking username availability (U2), so
    a second registration attempt fails as an invalid token (400), never
    as a username collision (409). Handle that by falling back to a plain
    login on that 400, rather than requiring every caller to track
    whether it's the first call against this particular vault.
    """
    register_response = client.post(
        "/api/auth/register",
        json={"username": username, "password": password, "token": _SETUP_TOKEN},
    )
    if register_response.status_code not in (201, 400):
        raise AssertionError(
            f"unexpected /api/auth/register response: {register_response.text}"
        )

    login_response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    if login_response.status_code != 200:
        raise AssertionError(
            f"unexpected /api/auth/login response: {login_response.text}"
        )
    return str(login_response.json()["access_token"])


def issue_test_api_token(
    client: TestClient, username: str = "mcp-test-user", password: str = _PASSWORD
) -> str:
    """Register/log in for real (via `issue_test_access_token()`), then
    mint a real personal API token through `POST /api/tokens` and return
    its plaintext -- for tests that need to prove the PAT credential
    shape specifically works end-to-end (e.g. through the live `/api/mcp`
    mount), not just the session-JWT shape `issue_test_access_token()`
    already covers."""
    access_token = issue_test_access_token(client, username, password)
    response = client.post(
        "/api/tokens",
        json={"name": "mcp-client"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if response.status_code != 201:
        raise AssertionError(f"unexpected POST /api/tokens response: {response.text}")
    return str(response.json()["token"])


def call_tool_over_http(
    client: TestClient, token: str, tool: str, arguments: dict[str, object]
) -> dict[str, Any]:
    """Call `tool` through the live `/api/mcp` mount as the account
    `token` belongs to -- a full initialize, initialized, tools/call
    exchange -- and return the JSON-RPC `result` of the call."""
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    initialized = client.post("/api/mcp", json=INITIALIZE_PAYLOAD, headers=headers)
    assert initialized.status_code == 200, initialized.text
    session_id = initialized.headers.get("mcp-session-id")
    if session_id:
        headers["mcp-session-id"] = session_id
    notified = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=headers,
    )
    assert notified.status_code in (200, 202), notified.text
    response = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return dict(_json_rpc_message(response.text)["result"])


def _json_rpc_message(body: str) -> dict[str, Any]:
    """The JSON-RPC message in a response body, whether sent as plain
    JSON or as one server-sent event."""
    if body.lstrip().startswith("{"):
        return dict(json.loads(body))
    data = [
        line.removeprefix("data:").strip()
        for line in body.splitlines()
        if line.startswith("data:")
    ]
    return dict(json.loads(data[-1]))


# In-memory MCP servers over a vault registry, for `fastmcp.Client(mcp)`
# calls signed in through conftest.py's `mcp_caller`.


def member_accounts_db() -> AccountsStore:
    """An accounts database holding only account `1`, a plain
    member -- the account `mcp_caller` signs in as -- with no access
    rules, so it may use the main vault and no other."""
    auth_db = connect_accounts(another=True)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at)"
            " VALUES (1, 'member', 'unused', %s)",
            (datetime.now(UTC).isoformat(),),
        )
    return auth_db


def vault_runtime(position: int, conn: sqlite3.Connection) -> VaultRuntime:
    """The runtime of the settings' vault at `position` (0 is the main
    vault), indexed in `conn`."""
    return VaultRuntime(
        config=get_settings().vault_configs()[position],
        conn=conn,
        pending_renames=PendingRenameCache(window_seconds=30),
    )


# Several vaults: the main one, a writable `work` keeping its daily notes
# and templates in folders of its own, and a read-only `archive`.

WORK_DAILY_FOLDER = "journal"
WORK_TEMPLATES_FOLDER = "blueprints"


def extra_vaults_env(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, ...] = ("work", "archive"),
) -> dict[str, Path]:
    """Point the settings at `vault` plus the extra vaults `names`, in
    folders next to it, and return every vault's folder by name."""
    entries: dict[str, dict[str, object]] = {
        "work": {
            "daily_note_folder": WORK_DAILY_FOLDER,
            "templates_folder": WORK_TEMPLATES_FOLDER,
        },
        "archive": {
            "read_only": True,
            # A read-only vault's index must live outside it.
            "index_path": str(vault.parent / "state" / "archive.sqlite3"),
        },
    }
    dirs = {"default": vault}
    extras = []
    for name in names:
        dirs[name] = vault.parent / name
        dirs[name].mkdir()
        extras.append({"name": name, "path": str(dirs[name]), **entries[name]})
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(extras))
    get_settings.cache_clear()
    return dirs


def add_accounts(auth_db: AccountsStore) -> tuple[str, str]:
    """An admin and a plain account, as the ids a token would carry."""
    created = datetime.now(UTC).isoformat()
    ids = []
    for username, is_admin in (("admin", True), ("member", False)):
        cursor = run(
            auth_db,
            "INSERT INTO users (username, password_hash, is_admin, created_at) "
            "VALUES (%s, 'unused', %s, %s) RETURNING id",
            (username, is_admin, created),
        )
        ids.append(str(cursor.fetchone()["id"]))
    return ids[0], ids[1]


@contextmanager
def multi_vault_mcp(
    db: sqlite3.Connection, auth_db: AccountsStore
) -> Iterator[FastMCP]:
    """The MCP server over every vault the settings describe, each
    indexed from its folder -- the main one in `db`."""
    configs = get_settings().vault_configs()
    app = FastAPI()
    app.state.vaults = {}
    app.state.default_vault = configs[0].name
    app.state.auth_db = auth_db
    extra_conns: list[sqlite3.Connection] = []
    try:
        for position, config in enumerate(configs):
            if config.is_default:
                conn = db
            else:
                conn = connect(config.index_path)
                extra_conns.append(conn)
            rebuild_index(conn, config.root)
            app.state.vaults[config.name] = vault_runtime(position, conn)
        yield create_mcp_server(app)
    finally:
        for conn in extra_conns:
            conn.close()


@contextmanager
def member_mcp(
    db: sqlite3.Connection, auth_db: AccountsStore, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[FastMCP, str]]:
    """`multi_vault_mcp` with a plain account that only its rules give a vault,
    and that account's id."""
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "none")
    get_settings.cache_clear()
    _, member_id = add_accounts(auth_db)
    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            yield mcp, member_id
    finally:
        get_settings.cache_clear()
