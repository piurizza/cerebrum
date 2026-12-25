"""Vault access is one ladder -- none, read, propose, write, maintainer,
owner -- and every route and tool decides by level (R5, KTD6). Propose
callers are routed, not refused, on create, edit and delete (R6, until
merge requests exist: a clear refusal at one seam per path); moves, task
changes and uploads need write. Agents are capped at write (R28), a
read-only token at read, a read-only vault at read."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP

from cerebrum.accounts.service import NO_PASSWORD_HASH
from cerebrum.accounts.vault_access import (
    MAIN_VAULT_KEY,
    at_least,
    rule_key,
    vault_role,
)
from cerebrum.accounts.vault_policy import VaultPolicy, set_vault_policy
from cerebrum.proposals import PROPOSALS_NOT_AVAILABLE
from cerebrum.settings import ROLE_LADDER, VaultConfig, get_settings
from tests.mcp_test_support import (
    add_accounts,
    call_tool_over_http,
    extra_vaults_env,
    issue_test_access_token,
    multi_vault_mcp,
)
from tests.test_mcp_tools import _call, _write_note
from tests.test_read_only_api import _PNG_BYTES
from tests.test_vault_routes import sign_up_member, vault_config
from tests.vault_rows import add_rule, set_default, vault_id

_ADMIN = "1"
_MEMBER = "2"
_AGENT = "3"
_MAIN = vault_config(is_default=True)
_WORK = vault_config()

_HIDDEN = "hidden"
_OK = "ok"
_READ_ONLY = "read-only"
_PROPOSALS = "proposals-not-available"
_NEEDS_WRITE = "needs-write"
_NOT_ADMIN = "not-admin"

# What each level gets on each kind of REST route: reading, a create, an
# edit and a delete (the kinds a propose account's change becomes a
# request on), a move, a task change and an upload (write only), and an
# admin route. `admin` is an administrator, whatever its rules say.
_REST_ROUTES = ("read", "create", "edit", "delete", "move", "task", "upload", "admin")
_REST_EXPECTED: dict[str, tuple[str, ...]] = {
    "none": (_HIDDEN,) * 7 + (_NOT_ADMIN,),
    "read": (_OK,) + (_READ_ONLY,) * 6 + (_NOT_ADMIN,),
    "propose": (_OK,) + (_PROPOSALS,) * 3 + (_NEEDS_WRITE,) * 3 + (_NOT_ADMIN,),
    "write": (_OK,) * 7 + (_NOT_ADMIN,),
    "maintainer": (_OK,) * 7 + (_NOT_ADMIN,),
    "owner": (_OK,) * 7 + (_NOT_ADMIN,),
    "admin": (_OK,) * 8,
}


@pytest.fixture
def accounts(auth_db: sqlite3.Connection) -> sqlite3.Connection:
    """`auth_db` holding the admin `1`, the person `2` and the agent `3`."""
    created = datetime.now(UTC).isoformat()
    with auth_db:
        auth_db.executemany(
            "INSERT INTO users"
            " (id, username, password_hash, is_admin, created_at, kind)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, "admin", "x", 1, created, "person"),
                (2, "member", "x", 0, created, "person"),
                (3, "bot", NO_PASSWORD_HASH, 0, created, "agent"),
            ],
        )
    return auth_db


def _rule(
    auth_db: sqlite3.Connection, user_id: str, vault: VaultConfig, role: str
) -> None:
    add_rule(auth_db, int(user_id), rule_key(vault), role)


def _default(auth_db: sqlite3.Connection, vault: VaultConfig, level: str) -> None:
    set_default(auth_db, rule_key(vault), level)


# The ladder itself.


@pytest.mark.parametrize(
    ("level", "required", "expected"),
    [
        *[(low, low, True) for low in ROLE_LADDER],
        ("owner", "read", True),
        ("maintainer", "write", True),
        ("write", "propose", True),
        ("propose", "read", True),
        ("propose", "write", False),
        ("read", "propose", False),
        ("write", "maintainer", False),
        ("maintainer", "owner", False),
        (None, "read", False),
        (None, "none", False),
    ],
)
def test_at_least_compares_ladder_positions(
    level: str | None, required: str, expected: bool
) -> None:
    assert at_least(level, required) is expected  # type: ignore[arg-type]


@pytest.mark.parametrize("level", ["read", "propose", "write", "maintainer", "owner"])
def test_a_rule_gives_its_level_on_every_rung(
    accounts: sqlite3.Connection, level: str
) -> None:
    _rule(accounts, _MEMBER, _WORK, level)

    assert vault_role(accounts, _MEMBER, _WORK) == level


def test_an_admin_acts_as_the_owner_of_every_vault_whatever_its_rules(
    accounts: sqlite3.Connection,
) -> None:
    _rule(accounts, _ADMIN, _WORK, "read")
    _rule(accounts, _ADMIN, _MAIN, "none")

    assert vault_role(accounts, _ADMIN, _WORK) == "owner"
    assert vault_role(accounts, _ADMIN, _MAIN) == "owner"


def test_a_read_only_vault_caps_every_level_at_read(
    accounts: sqlite3.Connection,
) -> None:
    archive = vault_config("archive", read_only=True)
    for level in ("propose", "write", "maintainer", "owner"):
        _rule(accounts, _MEMBER, archive, level)
        assert vault_role(accounts, _MEMBER, archive) == "read", level
    assert vault_role(accounts, _ADMIN, archive) == "read"


# Agents: capped at write (R28).


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("read", "read"),
        ("propose", "propose"),
        ("write", "write"),
        ("maintainer", "write"),
        ("owner", "write"),
    ],
)
def test_an_agent_never_resolves_above_write_even_with_a_stored_rule(
    accounts: sqlite3.Connection, stored: str, expected: str
) -> None:
    """The rule is inserted directly, past `set_vault_rule`'s refusal."""
    _rule(accounts, _AGENT, _WORK, stored)

    assert vault_role(accounts, _AGENT, _WORK) == expected


def test_an_agent_that_is_also_an_admin_is_still_capped_at_write(
    accounts: sqlite3.Connection,
) -> None:
    """An admin flag is not a rule: it acts as owner, and the agent cap
    brings that down to write on every vault."""
    with accounts:
        accounts.execute("UPDATE users SET is_admin = 1 WHERE id = ?", (_AGENT,))

    assert vault_role(accounts, _AGENT, _WORK) == "write"
    assert vault_role(accounts, _AGENT, _MAIN) == "write"


def test_a_provider_account_without_a_password_is_a_person_not_an_agent(
    accounts: sqlite3.Connection,
) -> None:
    with accounts:
        accounts.execute(
            "INSERT INTO oidc_identities (issuer, subject, user_id, created_at)"
            " VALUES ('https://idp.example', 'sub-1', ?, ?)",
            (_AGENT, datetime.now(UTC).isoformat()),
        )
        accounts.execute("UPDATE users SET kind = 'person' WHERE id = ?", (_AGENT,))
    _rule(accounts, _AGENT, _WORK, "owner")

    assert vault_role(accounts, _AGENT, _WORK) == "owner"


def test_an_agent_without_a_rule_gets_nothing_whatever_the_vault_default(
    accounts: sqlite3.Connection,
) -> None:
    """Decision 3: a vault's default is for people. An agent reaches a vault
    through an explicit rule only."""
    _default(accounts, _WORK, "write")
    _default(accounts, _MAIN, "write")

    assert vault_role(accounts, _AGENT, _WORK) is None
    assert vault_role(accounts, _AGENT, _MAIN) is None
    open_main = vault_config(is_default=True, access_without_rule="write")
    assert vault_role(accounts, _AGENT, open_main) is None
    assert vault_role(accounts, _MEMBER, _WORK) == "write"


def test_an_agent_with_an_explicit_rule_is_unaffected_by_the_vault_default(
    accounts: sqlite3.Connection,
) -> None:
    _default(accounts, _WORK, "read")
    _rule(accounts, _AGENT, _WORK, "propose")
    _rule(accounts, _AGENT, _MAIN, "none")

    assert vault_role(accounts, _AGENT, _WORK) == "propose"
    assert vault_role(accounts, _AGENT, _MAIN) is None


# The vault's default (KTD18, AE7).


def test_without_a_settings_row_the_old_defaults_hold(
    accounts: sqlite3.Connection,
) -> None:
    assert vault_role(accounts, _MEMBER, _MAIN) == "write"
    assert vault_role(accounts, _MEMBER, _WORK) is None
    read_main = vault_config(is_default=True, access_without_rule="read")
    assert vault_role(accounts, _MEMBER, read_main) == "read"


@pytest.mark.parametrize("main", [True, False])
def test_a_vault_default_of_propose_applies_to_an_account_without_a_rule(
    accounts: sqlite3.Connection, main: bool
) -> None:
    vault = _MAIN if main else _WORK
    _default(accounts, vault, "propose")

    assert vault_role(accounts, _MEMBER, vault) == "propose"
    assert vault_role(accounts, _AGENT, vault) is None


def test_an_explicit_rule_beats_the_vault_default(
    accounts: sqlite3.Connection,
) -> None:
    _default(accounts, _MAIN, "propose")
    _rule(accounts, _MEMBER, _MAIN, "write")

    assert vault_role(accounts, _MEMBER, _MAIN) == "write"
    _rule(accounts, _MEMBER, _MAIN, "none")
    assert vault_role(accounts, _MEMBER, _MAIN) is None


def test_a_stored_default_overrides_the_main_vault_setting_both_ways(
    accounts: sqlite3.Connection,
) -> None:
    main = vault_config(is_default=True, access_without_rule="write")
    _default(accounts, main, "none")
    assert vault_role(accounts, _MEMBER, main) is None

    none_main = vault_config(is_default=True, access_without_rule="none")
    _default(accounts, none_main, "read")
    assert vault_role(accounts, _MEMBER, none_main) == "read"


def test_a_settings_row_without_a_default_falls_back_to_the_setting(
    accounts: sqlite3.Connection,
) -> None:
    vault_id(accounts, MAIN_VAULT_KEY)
    set_vault_policy(
        accounts,
        MAIN_VAULT_KEY,
        VaultPolicy(access_without_rule=None, review_period_days=3),
    )

    assert vault_role(accounts, _MEMBER, _MAIN) == "write"
    assert vault_role(accounts, _MEMBER, _WORK) is None


def test_a_variable_for_the_main_vault_beats_the_stored_default(
    accounts: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KTD6: a non-blank `CEREBRUM_MAIN_VAULT_ACCESS` is first, the stored
    default second; blank leaves the stored one in force."""
    main = vault_config(is_default=True, access_without_rule="read")
    _default(accounts, main, "write")
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "read")
    get_settings.cache_clear()
    try:
        assert vault_role(accounts, _MEMBER, main) == "read"
        # An explicit rule still wins, and the lock is the main vault's only.
        _default(accounts, _WORK, "write")
        assert vault_role(accounts, _MEMBER, _WORK) == "write"
        _rule(accounts, _MEMBER, main, "propose")
        assert vault_role(accounts, _MEMBER, main) == "propose"
        with accounts:
            accounts.execute("DELETE FROM vault_rules")
        monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "")
        get_settings.cache_clear()
        assert vault_role(accounts, _MEMBER, main) == "write"
    finally:
        get_settings.cache_clear()


def test_a_vault_default_gives_an_extra_vault_access_to_accounts_without_a_rule(
    accounts: sqlite3.Connection,
) -> None:
    _default(accounts, _WORK, "read")

    assert vault_role(accounts, _MEMBER, _WORK) == "read"


def test_a_vault_default_never_exceeds_write(accounts: sqlite3.Connection) -> None:
    """The table refuses a higher default; were one stored anyway, it would
    still give write at most."""
    accounts.execute("PRAGMA ignore_check_constraints = ON")
    _default(accounts, _WORK, "owner")
    accounts.execute("PRAGMA ignore_check_constraints = OFF")

    assert vault_role(accounts, _MEMBER, _WORK) == "write"


# Over REST.


def _auth_db(client: TestClient) -> sqlite3.Connection:
    conn: sqlite3.Connection = client.app.state.auth_db
    return conn


def _rest_rule(client: TestClient, username: str, key: str, role: str) -> None:
    db = _auth_db(client)
    user_id = db.execute("SELECT id FROM users WHERE username = ?", (username,))
    add_rule(db, int(user_id.fetchone()["id"]), key, role)


@pytest.fixture
def admin(client: TestClient, vault: Path) -> TestClient:
    """`client` signed in as the first account, an admin, with notes
    `a.md`, `b.md`, `c.md` and `d.md` in the vault."""
    for name in ("a", "b", "c", "d"):
        _write_note(vault, f"{name}.md", f"---\ntitle: {name}\n---\nbody {name}\n")
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


_REFUSAL_BY_DETAIL = {
    "This vault is read-only": _READ_ONLY,
    "This token is read-only: it can only read notes": _READ_ONLY,
    "Admin privileges required": _NOT_ADMIN,
}


def _classify(response: httpx2.Response) -> str:
    if response.status_code == 404 and response.json() == {"detail": "Vault not found"}:
        return _HIDDEN
    if response.status_code < 300:
        return _OK
    detail = str(response.json().get("detail", ""))
    if response.status_code == 403:
        if detail in _REFUSAL_BY_DETAIL:
            return _REFUSAL_BY_DETAIL[detail]
        if PROPOSALS_NOT_AVAILABLE in detail:
            return _PROPOSALS
        if "needs write access" in detail:
            return _NEEDS_WRITE
    return f"{response.status_code} {detail}"


def _run_rest_routes(client: TestClient, headers: dict[str, str]) -> tuple[str, ...]:
    requests: dict[str, Callable[[], httpx2.Response]] = {
        "read": lambda: client.get("/api/notes/a.md", headers=headers),
        "create": lambda: client.put(
            "/api/notes/new.md", content="new", headers=headers
        ),
        "edit": lambda: client.put("/api/notes/a.md", content="edit", headers=headers),
        "delete": lambda: client.delete("/api/notes/b.md", headers=headers),
        "move": lambda: client.post(
            "/api/notes/c.md/move", json={"new_path": "moved.md"}, headers=headers
        ),
        "task": lambda: client.post(
            "/api/tasks",
            json={"text": "New", "date": "2026-10-26"},
            headers=headers,
        ),
        "upload": lambda: client.post(
            "/api/attachments",
            params={"note_path": "d.md"},
            content=_PNG_BYTES,
            headers={**headers, "Content-Type": "image/png"},
        ),
        "admin": lambda: client.get("/api/vault-rules", headers=headers),
    }
    return tuple(_classify(requests[kind]()) for kind in _REST_ROUTES)


@pytest.mark.parametrize(
    "level", ["none", "read", "propose", "write", "maintainer", "owner"]
)
def test_each_level_gets_the_expected_answer_on_each_kind_of_route(
    admin: TestClient, level: str
) -> None:
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, level)

    assert _run_rest_routes(admin, member) == _REST_EXPECTED[level]


def test_an_admin_gets_every_kind_of_route_whatever_its_rule_says(
    admin: TestClient,
) -> None:
    # The first account, the admin the `admin` fixture signed in as.
    _rest_rule(admin, "mcp-test-user", MAIN_VAULT_KEY, "read")

    assert _run_rest_routes(admin, {}) == _REST_EXPECTED["admin"]


def test_a_refused_propose_edit_and_delete_change_nothing(
    admin: TestClient, vault: Path
) -> None:
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, "propose")

    created = admin.put("/api/notes/new.md", content="new", headers=member)
    edited = admin.put("/api/notes/a.md", content="edit", headers=member)
    deleted = admin.delete("/api/notes/b.md", headers=member)

    assert [r.status_code for r in (created, edited, deleted)] == [403, 403, 403]
    assert not (vault / "new.md").exists()
    assert "body a" in (vault / "a.md").read_text()
    assert (vault / "b.md").exists()


def test_a_propose_upload_is_refused_before_the_body_is_read(
    admin: TestClient,
) -> None:
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, "propose")

    response = admin.post(
        "/api/attachments",
        params={"note_path": "d.md"},
        content=b"not an image",
        headers={**member, "Content-Type": "image/png"},
    )

    assert _classify(response) == _NEEDS_WRITE


def test_the_vault_list_reports_the_full_level_and_read_only_below_write(
    admin: TestClient,
) -> None:
    member = sign_up_member(admin)
    seen = {}
    for level in ("read", "propose", "write", "maintainer", "owner"):
        _rest_rule(admin, "member", MAIN_VAULT_KEY, level)
        (info,) = admin.get("/api/vaults", headers=member).json()
        settings = admin.get("/api/vault-settings", headers=member).json()
        seen[level] = (info["role"], info["read_only"], settings["read_only"])

    assert seen == {
        "read": ("read", True, True),
        "propose": ("propose", True, True),
        "write": ("write", False, False),
        "maintainer": ("maintainer", False, False),
        "owner": ("owner", False, False),
    }
    (listed,) = admin.get("/api/vaults").json()
    assert listed["role"] == "owner"


def test_a_vault_default_of_propose_routes_a_save_by_an_account_without_a_rule(
    admin: TestClient,
) -> None:
    """AE7: no rule on the vault, a default of propose."""
    member = sign_up_member(admin)
    set_vault_policy(
        _auth_db(admin), MAIN_VAULT_KEY, VaultPolicy(access_without_rule="propose")
    )

    saved = admin.put("/api/notes/a.md", content="edit", headers=member)
    read = admin.get("/api/notes/a.md", headers=member)

    assert _classify(saved) == _PROPOSALS
    assert read.status_code == 200
    _rest_rule(admin, "member", MAIN_VAULT_KEY, "write")
    assert (
        admin.put("/api/notes/a.md", content="edit", headers=member).status_code == 200
    )


def test_a_read_only_token_caps_a_maintainer_at_read(admin: TestClient) -> None:
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, "maintainer")
    created = admin.post(
        "/api/tokens", json={"name": "ro", "read_only": True}, headers=member
    )
    assert created.status_code == 201, created.text
    token = {"Authorization": f"Bearer {created.json()['token']}"}

    (info,) = admin.get("/api/vaults", headers=token).json()
    outcomes = _run_rest_routes(admin, token)

    assert (info["role"], info["read_only"]) == ("read", True)
    assert outcomes[:7] == (_OK,) + (_READ_ONLY,) * 6


def test_an_agent_with_a_stored_owner_rule_gets_write_over_rest(
    admin: TestClient,
) -> None:
    created = admin.post(
        "/api/accounts/agents",
        json={"username": "bot", "token_name": "bot-token", "vault": "default"},
    )
    assert created.status_code == 201, created.text
    agent = {"Authorization": f"Bearer {created.json()['token']}"}
    _rest_rule(admin, "bot", MAIN_VAULT_KEY, "owner")

    (info,) = admin.get("/api/vaults", headers=agent).json()
    outcomes = _run_rest_routes(admin, agent)

    assert info["role"] == "write"
    assert outcomes == _REST_EXPECTED["write"][:7] + (_NOT_ADMIN,)


# Over MCP.

_MCP_TOOLS = (
    "read",
    "create",
    "update",
    "append",
    "edit",
    "delete",
    "move",
    "task",
    "tick",
)
_MCP_EXPECTED: dict[str, tuple[str, ...]] = {
    "none": (_HIDDEN,) * 9,
    "read": (_OK,) + (_READ_ONLY,) * 8,
    "propose": (_OK,) + (_PROPOSALS,) * 5 + (_NEEDS_WRITE,) * 3,
    "write": (_OK,) * 9,
    "maintainer": (_OK,) * 9,
    "owner": (_OK,) * 9,
}


@pytest.fixture
def ladder_mcp(
    vault: Path,
    db: sqlite3.Connection,
    auth_db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    mcp_caller: Callable[..., None],
) -> Iterator[tuple[FastMCP, sqlite3.Connection, dict[str, Path]]]:
    """The vaults of `extra_vaults_env`, `work` holding notes `a.md` to
    `d.md` (`d.md` a task), seen by the plain account `member`."""
    dirs = extra_vaults_env(vault, monkeypatch)
    for name in ("a", "b", "c"):
        _write_note(
            dirs["work"], f"{name}.md", f"---\ntitle: {name}\n---\nbody {name}\n"
        )
    _write_note(dirs["work"], "t.md", "- [ ] buy milk\n")
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "none")
    get_settings.cache_clear()
    _, member_id = add_accounts(auth_db)
    mcp_caller(member_id)
    try:
        with multi_vault_mcp(db, auth_db) as mcp:
            yield mcp, auth_db, dirs
    finally:
        get_settings.cache_clear()


def _mcp_classify(result_text: str, is_error: bool) -> str:
    if not is_error:
        return _OK
    if result_text.startswith("No vault named"):
        return _HIDDEN
    if "read-only" in result_text:
        return _READ_ONLY
    if PROPOSALS_NOT_AVAILABLE in result_text:
        return _PROPOSALS
    if "needs write access" in result_text:
        return _NEEDS_WRITE
    return result_text


def _run_mcp_tools(mcp: FastMCP) -> tuple[str, ...]:
    calls: dict[str, tuple[str, dict[str, object]]] = {
        "read": ("get-note", {"path": "a.md"}),
        "create": ("create-note", {"path": "new.md", "content": "new"}),
        "update": (
            "update-note",
            {"path": "a.md", "content": "edit", "base_version": "*"},
        ),
        "append": ("append-to-note", {"path": "a.md", "content": "more"}),
        "edit": (
            "edit-note",
            {"path": "b.md", "old_text": "body b", "new_text": "body B"},
        ),
        "delete": ("delete-note", {"path": "c.md"}),
        "move": ("move-note", {"path": "b.md", "new_path": "moved.md"}),
        "task": ("add-task", {"text": "New", "date": "2026-10-26"}),
        "tick": (
            "set-task-done",
            {"path": "t.md", "line": 1, "text": "buy milk", "done": True},
        ),
    }
    outcomes = []
    for kind in _MCP_TOOLS:
        tool, args = calls[kind]
        result = _call(mcp, tool, {**args, "vault": "work"}, raise_on_error=False)
        text = str(result.content[0].text) if result.content else ""
        outcomes.append(_mcp_classify(text, result.is_error))
    return tuple(outcomes)


@pytest.mark.parametrize(
    "level", ["none", "read", "propose", "write", "maintainer", "owner"]
)
def test_each_level_gets_the_expected_answer_on_each_mcp_tool(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]], level: str
) -> None:
    mcp, auth_db, _ = ladder_mcp
    _rule(auth_db, _MEMBER, _WORK, level)

    assert _run_mcp_tools(mcp) == _MCP_EXPECTED[level]


def test_a_refused_propose_tool_call_changes_nothing(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, auth_db, dirs = ladder_mcp
    _rule(auth_db, _MEMBER, _WORK, "propose")

    _run_mcp_tools(mcp)

    work = dirs["work"]
    assert not (work / "new.md").exists()
    assert "body a" in (work / "a.md").read_text()
    assert "body b" in (work / "b.md").read_text()
    assert (work / "c.md").exists()
    assert "[ ] buy milk" in (work / "t.md").read_text()


def test_a_vault_default_of_propose_routes_a_tool_call_without_a_rule(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, auth_db, _ = ladder_mcp
    _default(auth_db, _WORK, "propose")

    assert _run_mcp_tools(mcp) == _MCP_EXPECTED["propose"]


def _tool_error(mcp: FastMCP, tool: str, args: dict[str, object]) -> str:
    result = _call(mcp, tool, {**args, "vault": "work"}, raise_on_error=False)
    assert result.is_error
    return str(result.content[0].text)  # type: ignore[union-attr]


def test_a_propose_caller_is_told_the_action_needs_write_and_proposing_waits(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, auth_db, _ = ladder_mcp
    _rule(auth_db, _MEMBER, _WORK, "propose")

    text = _tool_error(mcp, "add-task", {"text": "New", "date": "2026-10-26"})

    assert text == (
        "The vault 'work' needs write access for this. Your access there is "
        "propose, and proposing changes is not available yet, so nothing was written"
    )


def test_a_read_caller_is_told_its_level_on_a_write(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    """On a server with one vault there is no list-vaults to ask, so the
    refusal itself says the level."""
    mcp, auth_db, _ = ladder_mcp
    _rule(auth_db, _MEMBER, _WORK, "read")

    for tool, args in (
        ("create-note", {"path": "n.md", "content": "x"}),
        ("add-task", {"text": "New"}),
    ):
        assert _tool_error(mcp, tool, args) == (
            "The vault 'work' is read-only for you: your access there is read, "
            "so nothing was written"
        )


def test_a_vault_served_read_only_says_so_not_the_callers_level(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, auth_db, _ = ladder_mcp
    _rule(auth_db, _MEMBER, vault_config("archive", read_only=True), "owner")

    result = _call(
        mcp,
        "create-note",
        {"path": "n.md", "content": "x", "vault": "archive"},
        raise_on_error=False,
    )

    assert result.content[0].text == (  # type: ignore[union-attr]
        "The vault 'archive' is read-only; nothing was written"
    )


def test_a_propose_caller_is_refused_a_move_with_the_same_wording_over_rest(
    admin: TestClient,
) -> None:
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, "propose")

    moved = admin.post(
        "/api/notes/c.md/move", json={"new_path": "moved.md"}, headers=member
    )

    assert moved.status_code == 403
    assert moved.json()["detail"] == (
        "This needs write access to the vault. Your access there is propose, "
        "and proposing changes is not available yet, so nothing was written"
    )


def test_the_write_tools_say_a_propose_caller_is_refused_for_now(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, _, _ = ladder_mcp
    writers = {
        "create-note",
        "update-note",
        "append-to-note",
        "edit-note",
        "delete-note",
        "move-note",
        "add-task",
        "set-task-done",
    }

    async def descriptions() -> dict[str, str]:
        async with Client(mcp) as client:
            return {t.name: t.description or "" for t in await client.list_tools()}

    described = asyncio.run(descriptions())

    for name in writers:
        assert "Refused while your access is propose" in described[name], name
    assert "propose" not in described["get-note"]


def test_list_vaults_reports_the_full_level(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
) -> None:
    mcp, auth_db, _ = ladder_mcp
    seen = []
    for level in ("read", "propose", "maintainer"):
        _rule(auth_db, _MEMBER, _WORK, level)
        listed = _call(mcp, "list-vaults", {}).structured_content
        assert listed is not None
        (info,) = listed["result"]
        seen.append((info["role"], info["read_only"]))

    assert seen == [("read", True), ("propose", True), ("maintainer", False)]


def test_a_read_only_token_caps_a_maintainer_over_mcp(
    ladder_mcp: tuple[FastMCP, sqlite3.Connection, dict[str, Path]],
    mcp_caller: Callable[..., None],
) -> None:
    mcp, auth_db, _ = ladder_mcp
    _rule(auth_db, _MEMBER, _WORK, "maintainer")
    mcp_caller(_MEMBER, read_only=True)

    assert _run_mcp_tools(mcp) == _MCP_EXPECTED["read"]
    listed = _call(mcp, "list-vaults", {}).structured_content
    assert listed is not None
    assert listed["result"][0]["role"] == "read"


@pytest.mark.parametrize("level", ["read", "propose", "write"])
def test_deleted_notes_are_read_and_restored_with_write_access_only(
    admin: TestClient, level: str
) -> None:
    assert admin.delete("/api/notes/b.md").status_code == 204
    [deleted] = admin.get("/api/trash").json()["notes"]
    where = deleted["path"]
    member = sign_up_member(admin)
    _rest_rule(admin, "member", MAIN_VAULT_KEY, level)
    token = member["Authorization"].removeprefix("Bearer ")
    assert admin.get("/api/notes/a.md", headers=member).status_code == 200

    read = call_tool_over_http(admin, token, "get-note", {"path": where})
    back = {"path": where, "new_path": "b.md"}
    answers = [
        admin.get("/api/trash", headers=member),
        admin.get(f"/api/notes/{where}", headers=member),
        admin.delete("/api/trash/.trash/x.md", headers=member),
        admin.post("/api/trash/restore", json={"path": where}, headers=member),
    ]
    moved = call_tool_over_http(admin, token, "move-note", back)

    codes = [answer.status_code for answer in answers]
    if level == "write":
        assert codes == [200, 200, 400, 200]
        assert not read.get("isError")
        assert moved["isError"]  # restored already
    else:
        assert codes == [403] * 4
        assert "needs write access" in read["content"][0]["text"]
        assert moved["isError"]
        assert admin.get("/api/trash").json()["total"] == 1
