"""Vault-addressed REST: `/api/v/<name>/...`, the bare alias for the main
vault, the access rule (`vault_role`) and `GET /api/vaults` -- and the
MCP tools' `vault` argument over the same live app."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import State

from cerebrum.api.deps import get_vault_access
from cerebrum.api.router import vault_router
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import PendingRenameCache
from cerebrum.read_only import VaultFolderMissingError, VaultReadOnlyError
from cerebrum.settings import AccessLevel, VaultConfig
from cerebrum.vaults import (
    VaultFailedToStartError,
    VaultNotFoundError,
    VaultRuntime,
    access_vault,
)
from tests.mcp_test_support import (
    add_accounts,
    call_tool_over_http,
    issue_test_access_token,
)
from tests.route_test_support import iter_routes

_PASSWORD = "correct horse battery staple"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"rest-of-file-does-not-matter-for-this-test"
_NOT_FOUND = {"detail": "Vault not found", "code": "vault_not_found"}
_READ_ONLY = {"detail": "This vault is read-only", "code": "vault_read_only"}
_FOLDER_MISSING = {
    "detail": "This vault's folder is missing, so nothing was written",
    "code": "vault_unavailable",
}
_FAILED_TO_START = {
    "code": "vault_unavailable",
    "detail": "This vault failed to start (its index could not be opened or "
    "built); see the server log. Nothing was written.",
}

_MAIN_A = "---\ntitle: Alpha\n---\nalphaword, see [B](b.md).\n\n- [ ] main task\n"
_MAIN_B = "---\ntitle: Bravo\n---\nBravo body\n"
_WORK_PLAN = "---\ntitle: Plan\n---\nworkword, see [Alpha](a.md).\n\n- [ ] work task\n"
_ARCHIVE_OLD = "---\ntitle: Old\n---\nOld body\n\n- [ ] old task\n"


def _snapshot(root: Path) -> dict[str, str]:
    """Every file and folder under `root` except its `.cerebrum/` state,
    files mapped to their SHA-256 -- any write, new folder or deletion
    changes it."""
    return {
        entry.relative_to(root).as_posix(): (
            hashlib.sha256(entry.read_bytes()).hexdigest() if entry.is_file() else "/"
        )
        for entry in root.rglob("*")
        if ".cerebrum" not in entry.relative_to(root).parts
    }


def _index_dump(index_path: Path) -> list[str]:
    """Every row of the index at `index_path`, read on a connection of its
    own so the test never shares the lifespan's."""
    conn = sqlite3.connect(index_path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.fixture
def vault_dirs(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    """The main vault plus a writable `work` and a read-only `archive`,
    seeded before the app starts so the startup scan indexes them. Request
    it before `client` so the app is built with all three."""
    work = tmp_path / "work"
    archive = tmp_path / "archive"
    work.mkdir()
    archive.mkdir()
    (vault / "a.md").write_text(_MAIN_A, encoding="utf-8")
    (vault / "b.md").write_text(_MAIN_B, encoding="utf-8")
    (work / "plan.md").write_text(_WORK_PLAN, encoding="utf-8")
    (work / "a.md").write_text("---\ntitle: Work A\n---\nwork a\n", encoding="utf-8")
    (archive / "old.md").write_text(_ARCHIVE_OLD, encoding="utf-8")
    # A read-only vault's index must live outside it.
    archive_index = tmp_path / "state" / "archive.sqlite3"
    extras = [
        {"name": "work", "path": str(work)},
        {"name": "archive", "path": str(archive), "read_only": True},
    ]
    extras[1]["index_path"] = str(archive_index)
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(extras))
    return {"default": vault, "work": work, "archive": archive}


@pytest.fixture
def admin(vault_dirs: dict[str, Path], client: TestClient) -> TestClient:
    """`client` signed in as the first account, which is an admin."""
    del vault_dirs
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


@pytest.fixture
def member_headers(admin: TestClient) -> dict[str, str]:
    """`sign_up_member`'s bearer header."""
    return sign_up_member(admin)


def sign_up_member(admin: TestClient, username: str = "member") -> dict[str, str]:
    """A bearer header for a second, non-admin account named `username`
    (`member` unless a test needs more than one), invited by `admin`, a
    client signed in as an admin."""
    invite = admin.post("/api/invites")
    assert invite.status_code == 201, invite.text
    registered = admin.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": _PASSWORD,
            "token": invite.json()["token"],
        },
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["is_admin"] is False
    login = admin.post(
        "/api/auth/login", json={"username": username, "password": _PASSWORD}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _paths(response: httpx2.Response) -> set[str]:
    assert response.status_code == 200, response.text
    return {item["path"] for item in response.json()}


# AE1 and the access rule.


def test_non_admin_gets_404_on_another_vault_like_an_unknown_one(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    work = admin.get("/api/v/work/notes", headers=member_headers)
    unknown = admin.get("/api/v/nope/notes", headers=member_headers)

    assert work.status_code == 404
    assert unknown.status_code == 404
    assert work.json() == unknown.json() == _NOT_FOUND


def test_admin_reaches_every_vault(admin: TestClient) -> None:
    assert _paths(admin.get("/api/v/work/notes")) == {"plan.md", "a.md"}
    assert _paths(admin.get("/api/v/archive/notes")) == {"old.md"}
    assert admin.get("/api/v/nope/notes").json() == _NOT_FOUND


def test_non_admin_reaches_the_main_vault_by_name_and_bare(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    by_name = admin.get("/api/v/default/notes", headers=member_headers)
    bare = admin.get("/api/notes", headers=member_headers)

    assert _paths(by_name) == _paths(bare) == {"a.md", "b.md"}


def test_non_admin_is_refused_other_vaults_on_every_route(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    requests = [
        ("GET", "/api/v/work/notes/plan.md"),
        ("GET", "/api/v/work/search?q=workword"),
        ("GET", "/api/v/work/graph"),
        ("GET", "/api/v/work/tasks"),
        ("GET", "/api/v/work/vault-settings"),
        ("PUT", "/api/v/work/notes/plan.md"),
        ("DELETE", "/api/v/work/notes/plan.md"),
    ]
    for method, url in requests:
        response = admin.request(method, url, headers=member_headers, content="x")
        assert response.status_code == 404, f"{method} {url}"
        assert response.json() == _NOT_FOUND
    assert (admin.get("/api/v/work/notes/plan.md")).status_code == 200


def test_every_vault_scoped_route_refuses_a_non_admin_another_vault(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    """Walks the vault-scoped router itself, so a route added later is
    covered without being listed here. The router-level `get_vault_access`
    is what refuses a route that forgets to ask for its vault."""
    routes = sorted(set(iter_routes(vault_router.routes, "/api/v/work")))
    covered = {
        ("GET", "/api/v/work/attachments/{path:path}"),
        ("GET", "/api/v/work/attachments/find"),
        ("POST", "/api/v/work/attachments"),
        ("POST", "/api/v/work/notes/{path:path}/move"),
        ("POST", "/api/v/work/tasks"),
        ("GET", "/api/v/work/tasks/done"),
        ("POST", "/api/v/work/tasks/done"),
        ("GET", "/api/v/work/notes"),
        ("GET", "/api/v/work/notes/{path:path}/backlinks"),
    }

    assert covered <= set(routes)
    assert any(dep.dependency is get_vault_access for dep in vault_router.dependencies)
    for method, path in routes:
        url = path.replace("{path:path}", "plan.md")
        response = admin.request(method, url, headers=member_headers, content="x")
        assert response.status_code == 404, f"{method} {path}"
        assert response.json() == _NOT_FOUND, f"{method} {path}"


@pytest.fixture
def unscoped_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """A throwaway route on the real `vault_router` whose handler never
    asks for its vault, added before the app is built and removed after
    the test. Request it before `admin`."""
    monkeypatch.setattr(vault_router, "routes", list(vault_router.routes))

    @vault_router.get("/unscoped-probe")
    def unscoped_probe_route() -> dict[str, str]:
        return {"reached": "yes"}


def test_the_router_level_check_refuses_a_route_that_never_asks_for_its_vault(
    unscoped_probe: None, admin: TestClient, member_headers: dict[str, str]
) -> None:
    """The guard behind every vault-scoped route: no handler opts in, so
    a route that forgets `get_vault` is refused all the same -- on the
    `/v/{vault}` copy; the bare copy is the main vault, which everyone
    may read."""
    del unscoped_probe
    reached = {"reached": "yes"}

    member_work = admin.get("/api/v/work/unscoped-probe", headers=member_headers)
    member_nope = admin.get("/api/v/nope/unscoped-probe", headers=member_headers)
    member_bare = admin.get("/api/unscoped-probe", headers=member_headers)
    admin_work = admin.get("/api/v/work/unscoped-probe")

    assert (member_work.status_code, member_work.json()) == (404, _NOT_FOUND)
    assert (member_nope.status_code, member_nope.json()) == (404, _NOT_FOUND)
    assert (member_bare.status_code, member_bare.json()) == (200, reached)
    assert (admin_work.status_code, admin_work.json()) == (200, reached)


def test_a_demoted_admin_loses_other_vaults_on_the_next_call(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    """`vault_role` reads `is_admin` fresh on every call, never from the
    token: the same token loses `work` as soon as the account is demoted."""
    token = _bearer(admin.headers)
    assert admin.get("/api/v/work/notes").status_code == 200
    assert not call_tool_over_http(admin, token, "list-notes", {"vault": "work"})[
        "isError"
    ]

    auth_db = sqlite3.connect(vault_dirs["default"] / ".cerebrum" / "auth.sqlite3")
    try:
        with auth_db:
            auth_db.execute("UPDATE users SET is_admin = 0")
    finally:
        auth_db.close()

    rest = admin.get("/api/v/work/notes")
    mcp = call_tool_over_http(admin, token, "list-notes", {"vault": "work"})

    assert rest.status_code == 404
    assert rest.json() == _NOT_FOUND
    assert mcp["isError"], mcp
    assert mcp["content"][0]["text"] == (
        "No vault named 'work'; call list-vaults to see the vaults you can use"
    )
    assert admin.get("/api/notes").status_code == 200


def test_a_vault_query_on_a_bare_route_is_ignored(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    """Only the `/v/{vault}` path picks a vault: a bare route always
    serves the main vault, whatever `?vault=` says."""
    main = {"a.md", "b.md"}

    as_member = admin.get(
        "/api/notes", params={"vault": "work"}, headers=member_headers
    )

    assert _paths(admin.get("/api/notes", params={"vault": "work"})) == main
    assert _paths(as_member) == main
    assert _paths(admin.get("/api/notes", params={"vault": "nope"})) == main
    assert admin.get("/api/notes/plan.md", params={"vault": "work"}).status_code == 404


def test_the_schema_has_the_vault_path_parameter_and_no_vault_query(
    admin: TestClient,
) -> None:
    paths = admin.get("/openapi.json").json()["paths"]
    vault_scoped = {path: item for path, item in paths.items() if "/v/{vault}" in path}

    assert "/api/v/{vault}/notes" in vault_scoped
    assert not any(path.startswith("/api/notes") for path in paths)
    for path, item in vault_scoped.items():
        for method, operation in item.items():
            vault_params = [
                (p["in"], p["required"])
                for p in operation.get("parameters", [])
                if p["name"] == "vault"
            ]
            assert vault_params == [("path", True)], f"{method} {path}"


def vault_config(
    name: str | None = None,
    *,
    is_default: bool = False,
    read_only: bool = False,
    access_without_rule: AccessLevel | None = None,
) -> VaultConfig:
    """A vault's config for tests that never touch its folder. Without
    `name`, the main vault is `default` and any other `work`. Without
    `access_without_rule`, the main vault gives every account `write` (the
    default `CEREBRUM_MAIN_VAULT_ACCESS`) and any other vault nothing."""
    if access_without_rule is None:
        access_without_rule = "write" if is_default else "none"
    return VaultConfig(
        name=name or ("default" if is_default else "work"),
        root=Path("/nowhere"),
        index_path=Path("/nowhere/index.sqlite3"),
        read_only=read_only,
        daily_note_folder="daily",
        templates_folder="templates",
        link_format="markdown",
        home_note="",
        is_default=is_default,
        access_without_rule=access_without_rule,
    )


# `access_vault`: the one decision REST (`api/deps.py`) and MCP
# (`mcp/context.py`) both map to their own refusals.


def _registry(tmp_path: Path, *, read_only: bool = False) -> State:
    state = State()
    state.default_vault = "default"
    state.vaults = {}
    for is_default in (True, False):
        config = replace(
            vault_config(is_default=is_default, read_only=read_only and not is_default),
            root=tmp_path / ("default" if is_default else "work"),
        )
        state.vaults[config.name] = VaultRuntime(
            config=config,
            conn=sqlite3.connect(":memory:"),
            pending_renames=PendingRenameCache(window_seconds=30),
        )
    return state


def test_access_vault_resolves_a_name_or_the_main_vault(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    state = _registry(tmp_path)
    (tmp_path / "work").mkdir()
    admin_id, _ = add_accounts(auth_db)

    work = access_vault(state, auth_db, Caller(admin_id), "work", need="write")
    main = access_vault(state, auth_db, Caller(admin_id), None, need="read")

    assert (work.runtime.config.name, work.role) == ("work", "owner")
    assert (main.runtime.config.name, main.role) == ("default", "owner")


def test_access_vault_refuses_unknown_and_forbidden_vaults_alike(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    state = _registry(tmp_path)
    _, member_id = add_accounts(auth_db)

    for name in ("work", "nope"):
        with pytest.raises(VaultNotFoundError) as refused:
            access_vault(state, auth_db, Caller(member_id), name, need="read")
        assert refused.value.name == name


def test_access_vault_refuses_a_write_to_a_read_only_vault(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    state = _registry(tmp_path, read_only=True)
    (tmp_path / "work").mkdir()
    admin_id, _ = add_accounts(auth_db)

    assert (
        access_vault(state, auth_db, Caller(admin_id), "work", need="read").role
        == "read"
    )
    with pytest.raises(VaultReadOnlyError):
        access_vault(state, auth_db, Caller(admin_id), "work", need="write")


def test_access_vault_caps_a_read_only_token_at_read(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    """KTD3: the account's role, capped for a read-only token. A vault the
    account cannot use stays unknown, not read-only."""
    state = _registry(tmp_path)
    (tmp_path / "work").mkdir()
    admin_id, member_id = add_accounts(auth_db)
    admin = Caller(admin_id, token_id=1, read_only=True)

    for name in ("work", None):
        assert access_vault(state, auth_db, admin, name, need="read").role == "read"
        with pytest.raises(VaultReadOnlyError):
            access_vault(state, auth_db, admin, name, need="write")
    with pytest.raises(VaultNotFoundError):
        access_vault(
            state, auth_db, Caller(member_id, read_only=True), "work", need="write"
        )


def test_access_vault_refuses_a_write_only_to_a_missing_extra_vault_folder(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    """The main vault's folder is recreated on write, as a single-vault
    install always has; an extra vault's never is."""
    state = _registry(tmp_path)
    admin_id, _ = add_accounts(auth_db)

    main = access_vault(state, auth_db, Caller(admin_id), "default", need="write")
    with pytest.raises(VaultFolderMissingError):
        access_vault(state, auth_db, Caller(admin_id), "work", need="write")
    assert main.runtime.config.is_default


def test_access_vault_tells_a_vault_that_failed_to_start_from_a_missing_folder(
    auth_db: AccountsStore, tmp_path: Path
) -> None:
    """An extra vault whose index failed to start has its folder: the
    folder-missing text would send the user looking in the wrong place.
    With the folder gone as well, that text is the one that helps."""
    state = _registry(tmp_path)
    state.vaults["work"].available = False
    (tmp_path / "work").mkdir()
    admin_id, _ = add_accounts(auth_db)

    with pytest.raises(VaultFailedToStartError) as failed:
        access_vault(state, auth_db, Caller(admin_id), "work", need="write")
    (tmp_path / "work").rmdir()
    with pytest.raises(VaultFolderMissingError) as missing:
        access_vault(state, auth_db, Caller(admin_id), "work", need="write")

    assert str(failed.value) == _FAILED_TO_START["detail"]
    assert str(missing.value) == _FOLDER_MISSING["detail"]
    assert (
        access_vault(state, auth_db, Caller(admin_id), "work", need="read").role
        == "owner"
    )


# Bare paths and `/v/default` are the same vault.


@pytest.mark.parametrize(
    "rest",
    [
        "/notes",
        "/notes/a.md",
        "/notes/b.md/backlinks",
        "/search?q=alphaword",
        "/graph",
        "/tasks",
        "/tasks/done?since=2026-01-01",
        "/vault-settings",
    ],
)
def test_bare_and_default_answer_the_same(admin: TestClient, rest: str) -> None:
    bare = admin.get(f"/api{rest}")
    by_name = admin.get(f"/api/v/default{rest}")

    assert bare.status_code == 200, bare.text
    assert by_name.status_code == 200
    assert bare.json() == by_name.json()


# A note in `work` stays out of the main vault, and the other way round.


def test_a_work_note_is_absent_from_the_main_vault(admin: TestClient) -> None:
    assert "plan.md" not in _paths(admin.get("/api/notes"))
    assert _paths(admin.get("/api/search", params={"q": "workword"})) == set()
    graph = admin.get("/api/graph").json()
    assert "plan.md" not in {node["path"] for node in graph["nodes"]}
    assert {task["text"] for task in admin.get("/api/tasks").json()} == {"main task"}
    assert admin.get("/api/notes/plan.md").status_code == 404

    assert _paths(admin.get("/api/v/work/search", params={"q": "workword"})) == {
        "plan.md"
    }
    work_graph = admin.get("/api/v/work/graph").json()
    assert {edge["source"] for edge in work_graph["edges"]} == {"plan.md"}
    assert {task["text"] for task in admin.get("/api/v/work/tasks").json()} == {
        "work task"
    }
    assert _paths(admin.get("/api/v/work/notes/a.md/backlinks")) == {"plan.md"}
    work_a = admin.get("/api/v/work/notes/a.md").json()
    assert work_a["title"] == "Work A"


def test_vault_settings_describe_the_addressed_vault(admin: TestClient) -> None:
    assert admin.get("/api/vault-settings").json()["read_only"] is False
    assert admin.get("/api/v/archive/vault-settings").json()["read_only"] is True


# Writes.


def test_read_only_extra_vault_refuses_writes(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    before = _snapshot(vault_dirs["archive"])
    responses = [
        admin.put("/api/v/archive/notes/old.md", content="overwritten"),
        admin.put(
            "/api/v/archive/notes/old.md",
            content="mine",
            headers={"X-Base-Version": "stale"},
        ),
        admin.delete("/api/v/archive/notes/old.md"),
        admin.post("/api/v/archive/notes/old.md/move", json={"new_path": "c.md"}),
        admin.post(
            "/api/v/archive/attachments",
            params={"note_path": "old.md"},
            content=_PNG_BYTES,
            headers={"Content-Type": "image/png"},
        ),
        admin.post("/api/v/archive/tasks", json={"text": "New", "date": "2026-10-26"}),
        admin.post(
            "/api/v/archive/tasks/done",
            json={
                "path": "old.md",
                "line": 6,
                "text": "old task",
                "done": True,
                "date": "2026-10-26",
            },
        ),
    ]

    for response in responses:
        assert response.status_code == 403, response.text
        assert response.json() == _READ_ONLY
    assert _snapshot(vault_dirs["archive"]) == before
    assert (
        admin.put("/api/notes/new.md", content="main still writes").status_code == 200
    )


def test_conditional_put_under_a_vault_refuses_a_stale_version(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    response = admin.put(
        "/api/v/work/notes/plan.md",
        content="mine",
        headers={"X-Base-Version": "stale"},
    )

    assert response.status_code == 412
    assert (vault_dirs["work"] / "plan.md").read_text(encoding="utf-8") == _WORK_PLAN


def _put_conditionally(client: TestClient) -> httpx2.Response:
    version = client.get("/api/v/work/notes/plan.md").json()["version"]
    return client.put(
        "/api/v/work/notes/plan.md",
        content="---\ntitle: Plan\n---\nrewritten\n",
        headers={"X-Base-Version": version},
    )


_WORK_WRITES: dict[str, Callable[[TestClient], httpx2.Response]] = {
    "put": lambda c: c.put("/api/v/work/notes/a.md", content="replaced in work"),
    "put_new": lambda c: c.put("/api/v/work/notes/b.md", content="new in work"),
    "put_conditional": _put_conditionally,
    "move": lambda c: c.post("/api/v/work/notes/a.md/move", json={"new_path": "b.md"}),
    "delete": lambda c: c.delete("/api/v/work/notes/a.md"),
    "upload": lambda c: c.post(
        "/api/v/work/attachments",
        params={"note_path": "a.md"},
        content=_PNG_BYTES,
        headers={"Content-Type": "image/png"},
    ),
    "add_task": lambda c: c.post(
        "/api/v/work/tasks", json={"text": "New", "date": "2026-10-26"}
    ),
    "tick": lambda c: c.post(
        "/api/v/work/tasks/done",
        json={
            "path": "plan.md",
            "line": 6,
            "text": "work task",
            "done": True,
            "date": "2026-10-26",
        },
    ),
}


@pytest.mark.parametrize("write", _WORK_WRITES.values(), ids=_WORK_WRITES)
def test_a_work_write_leaves_the_main_vault_and_its_index_alone(
    admin: TestClient,
    vault_dirs: dict[str, Path],
    write: Callable[[TestClient], httpx2.Response],
) -> None:
    # `work` shares `a.md` and `b.md` names with the main vault, so a write
    # that resolved the wrong folder or index would show up here.
    main_index = vault_dirs["default"] / ".cerebrum" / "index.sqlite3"
    main_files = _snapshot(vault_dirs["default"])
    main_rows = _index_dump(main_index)
    work_files = _snapshot(vault_dirs["work"])

    response = write(admin)

    assert response.status_code in (200, 201, 204), response.text
    assert _snapshot(vault_dirs["work"]) != work_files
    assert _snapshot(vault_dirs["default"]) == main_files
    assert _index_dump(main_index) == main_rows


# A vault whose folder is missing: never created, every write refused.


@pytest.mark.parametrize(
    "write",
    [w for name, w in _WORK_WRITES.items() if name != "put_conditional"],
    ids=[name for name in _WORK_WRITES if name != "put_conditional"],
)
def test_a_write_to_a_vault_whose_folder_is_missing_is_refused(
    admin: TestClient,
    vault_dirs: dict[str, Path],
    write: Callable[[TestClient], httpx2.Response],
) -> None:
    vault_dirs["work"].rename(vault_dirs["work"].with_name("gone"))

    response = write(admin)

    assert response.status_code == 503, response.text
    assert response.json() == _FOLDER_MISSING
    assert not vault_dirs["work"].exists()
    assert _ok_by_vault(admin) == {"default": True, "work": False, "archive": True}


def _ok_by_vault(client: TestClient) -> dict[str, bool]:
    response = client.get("/api/vaults")
    assert response.status_code == 200, response.text
    return {vault["name"]: vault["ok"] for vault in response.json()}


def test_a_vault_whose_path_is_a_file_is_not_ok(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    """A folder is what a vault needs: a regular file at its path counts
    as missing everywhere -- `GET /api/vaults`, the health check and the
    write refusal agree."""
    shutil.rmtree(vault_dirs["work"])
    vault_dirs["work"].write_text("not a folder", encoding="utf-8")

    write = admin.put("/api/v/work/notes/a.md", content="x")
    health = admin.get("/api/health")

    assert _ok_by_vault(admin) == {"default": True, "work": False, "archive": True}
    assert write.status_code == 503
    assert write.json() == _FOLDER_MISSING
    assert (health.status_code, health.json()["status"]) == (200, "degraded")


def test_a_write_to_the_main_vault_recreates_its_missing_folder(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    """Only an extra vault's missing folder refuses writes: the main
    vault's is recreated, as on a single-vault install before 0.6.0."""
    main = vault_dirs["default"]
    main.rename(main.with_name("moved-away"))

    bare = admin.put("/api/notes/new.md", content="hello")
    by_name = admin.put("/api/v/default/notes/other.md", content="hi")
    mcp = call_tool_over_http(
        admin,
        _bearer(admin.headers),
        "create-note",
        {"path": "third.md", "content": "hey"},
    )

    assert bare.status_code in (200, 201), bare.text
    assert by_name.status_code in (200, 201), by_name.text
    assert not mcp["isError"], mcp
    assert sorted(p.name for p in main.glob("*.md")) == [
        "new.md",
        "other.md",
        "third.md",
    ]


def test_the_nets_missing_folder_refusal_is_a_503_too(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write path that skipped `require_writable_vault` still answers
    with the net's refusal, not a 500."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise VaultFolderMissingError

    monkeypatch.setattr("cerebrum.api.notes.write_note_reporting_creation", refuse)

    response = admin.put("/api/v/work/notes/a.md", content="x")

    assert response.status_code == 503
    assert response.json() == _FOLDER_MISSING


# `GET /api/vaults`.


def test_vaults_lists_only_the_main_vault_for_a_non_admin(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    response = admin.get("/api/vaults", headers=member_headers)

    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "default",
            "is_default": True,
            "read_only": False,
            "role": "write",
            "manages": None,
            "link_format": "markdown",
            "note_problems": 0,
            "open_proposals": 0,
            "history": False,
            "logs_reads": False,
            "ok": True,
            "status": "ready",
            "source": "env",
            "unavailable_reason": None,
        }
    ]


def test_vaults_lists_every_vault_for_an_admin_main_first(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    vault_dirs["work"].rename(vault_dirs["work"].with_name("gone"))

    response = admin.get("/api/vaults")

    assert response.status_code == 200
    assert [
        (v["name"], v["is_default"], v["read_only"], v["role"], v["ok"])
        for v in response.json()
    ] == [
        ("default", True, False, "owner", True),
        ("work", False, False, "owner", False),
        ("archive", False, True, "read", True),
    ]


def _read_only_headers(client: TestClient) -> dict[str, str]:
    response = client.post("/api/tokens", json={"name": "assistant", "read_only": True})
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def test_vaults_reports_read_for_every_vault_to_a_read_only_token(
    admin: TestClient,
) -> None:
    response = admin.get("/api/vaults", headers=_read_only_headers(admin))

    assert response.status_code == 200
    assert [(v["name"], v["read_only"], v["role"]) for v in response.json()] == [
        ("default", True, "read"),
        ("work", True, "read"),
        ("archive", True, "read"),
    ]


def test_an_admins_read_only_token_reads_every_vault_and_changes_nothing(
    admin: TestClient, vault_dirs: dict[str, Path]
) -> None:
    """AE3 over REST. The refusals are the same in every vault, so they
    say nothing about which vaults exist."""
    headers = _read_only_headers(admin)
    before = {name: _snapshot(root) for name, root in vault_dirs.items()}

    for url in (
        "/api/notes/a.md",
        "/api/v/default/notes/b.md",
        "/api/v/work/notes/plan.md",
        "/api/v/archive/notes/old.md",
    ):
        assert admin.get(url, headers=headers).status_code == 200, url
    refusals = [
        ("PUT", "/api/v/work/notes/plan.md"),
        ("PUT", "/api/v/nope/notes/plan.md"),
        ("DELETE", "/api/notes/a.md"),
        ("POST", "/api/tokens"),
        ("GET", "/api/tokens"),
        ("GET", "/api/accounts"),
        ("POST", "/api/invites"),
        ("POST", "/api/accounts/1/deactivate"),
        ("GET", "/api/account/identity"),
    ]
    for method, url in refusals:
        response = admin.request(method, url, headers=headers, content="x")
        assert response.status_code == 403, f"{method} {url}"
    assert {name: _snapshot(root) for name, root in vault_dirs.items()} == before
    assert admin.get("/api/accounts").json()[0]["is_active"] is True


def test_vaults_needs_a_credential(client: TestClient) -> None:
    assert client.get("/api/vaults").status_code == 401


# No vault-scoped route may read the main vault's settings directly: one
# that did would read or write the main vault whatever the address said.

_MAIN_VAULT_SETTINGS = (
    "cerebrum_vault_path",
    "cerebrum_vault_read_only",
    "cerebrum_daily_note_folder",
    "cerebrum_templates_folder",
    "cerebrum_link_format",
)


@pytest.mark.parametrize("package", ["api", "mcp"])
def test_no_vault_scoped_module_reads_main_vault_settings(package: str) -> None:
    package_dir = Path(__file__).parent.parent / "src" / "cerebrum" / package
    pattern = re.compile(r"\b(" + "|".join(_MAIN_VAULT_SETTINGS) + r")\b")
    offenders = [
        f"{module.name}: {match.group(1)}"
        for module in sorted(package_dir.glob("*.py"))
        for match in pattern.finditer(module.read_text(encoding="utf-8"))
    ]

    assert offenders == []


# MCP over the live app: the token's account decides, as for REST.

_MCP_WORK_WRITES: dict[str, tuple[str, dict[str, object]]] = {
    "create": ("create-note", {"path": "b.md", "content": "new in work"}),
    "update": (
        "update-note",
        {"path": "a.md", "content": "replaced in work", "base_version": "*"},
    ),
    "append": ("append-to-note", {"path": "a.md", "content": "more"}),
    "edit": (
        "edit-note",
        {"path": "plan.md", "old_text": "workword", "new_text": "changed"},
    ),
    "delete": ("delete-note", {"path": "a.md"}),
    "move": ("move-note", {"path": "a.md", "new_path": "b.md"}),
    "add_task": ("add-task", {"text": "New", "date": "2026-10-26"}),
    "tick": (
        "set-task-done",
        {
            "path": "plan.md",
            "line": 6,
            "text": "work task",
            "done": True,
            "date": "2026-10-26",
        },
    ),
}


def _bearer(headers: httpx2.Headers | dict[str, str]) -> str:
    return str(headers["Authorization"]).removeprefix("Bearer ")


@pytest.mark.parametrize("write", _MCP_WORK_WRITES.values(), ids=_MCP_WORK_WRITES)
def test_an_mcp_write_to_work_leaves_the_main_vault_and_its_index_alone(
    admin: TestClient,
    vault_dirs: dict[str, Path],
    write: tuple[str, dict[str, object]],
) -> None:
    # `work` shares `a.md` and `b.md` names with the main vault, so a write
    # that resolved the wrong folder or index would show up here.
    main_index = vault_dirs["default"] / ".cerebrum" / "index.sqlite3"
    work_index = vault_dirs["work"] / ".cerebrum" / "index.sqlite3"
    main_files = _snapshot(vault_dirs["default"])
    main_rows = _index_dump(main_index)
    work_files = _snapshot(vault_dirs["work"])
    work_rows = _index_dump(work_index)
    tool, arguments = write

    result = call_tool_over_http(
        admin, _bearer(admin.headers), tool, {**arguments, "vault": "work"}
    )

    assert not result["isError"], result
    assert _snapshot(vault_dirs["work"]) != work_files
    assert _index_dump(work_index) != work_rows
    assert _snapshot(vault_dirs["default"]) == main_files
    assert _index_dump(main_index) == main_rows


def test_mcp_list_vaults_over_http_follows_the_tokens_account(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    def names(token: str) -> list[str]:
        result = call_tool_over_http(admin, token, "list-vaults", {})
        return [vault["name"] for vault in result["structuredContent"]["result"]]

    assert names(_bearer(admin.headers)) == ["default", "work", "archive"]
    assert names(_bearer(member_headers)) == ["default"]


def test_mcp_member_naming_work_over_http_gets_the_unknown_vault_error(
    admin: TestClient, member_headers: dict[str, str]
) -> None:
    def error(vault: str) -> str:
        result = call_tool_over_http(
            admin, _bearer(member_headers), "list-notes", {"vault": vault}
        )
        assert result["isError"], result
        return str(result["content"][0]["text"]).replace(vault, "X")

    assert error("work") == error("nope")


@pytest.mark.parametrize("write", _MCP_WORK_WRITES.values(), ids=_MCP_WORK_WRITES)
def test_an_mcp_write_to_a_vault_whose_folder_is_missing_is_refused(
    admin: TestClient,
    vault_dirs: dict[str, Path],
    write: tuple[str, dict[str, object]],
) -> None:
    vault_dirs["work"].rename(vault_dirs["work"].with_name("gone"))
    tool, arguments = write

    result = call_tool_over_http(
        admin, _bearer(admin.headers), tool, {**arguments, "vault": "work"}
    )

    assert result["isError"], result
    assert result["content"][0]["text"] == (
        "The vault 'work' has no folder right now; nothing was written"
    )
    assert not vault_dirs["work"].exists()
