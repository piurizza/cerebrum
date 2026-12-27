"""Vaults created, removed and restored while the server runs (U10, KTD11,
KTD12, KTD13, KTD16; AE5, AE6)."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import State

from cerebrum import runtime_vaults
from cerebrum.accounts.vault_policy import VaultPolicy, get_vault_policy
from cerebrum.api.vaults import vaults_for
from cerebrum.auth import Caller
from cerebrum.index import indexer, word_index
from cerebrum.index.db import connect_in_memory, list_notes
from cerebrum.index.indexer import PendingRenameCache
from cerebrum.main import _refuse_vaults_nested_on_the_host, create_app
from cerebrum.runtime_vaults import create_vault, remove_vault
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultNotFoundError, VaultRuntime, access_vault
from tests.accounts_sql import run
from tests.index_support import index_sql
from tests.mcp_test_support import (
    add_accounts,
    extra_vaults_env,
    issue_test_access_token,
    mcp_test_client,
    set_test_app_env,
)
from tests.test_vault_routes import sign_up_member, vault_config
from tests.vault_rows import add_rule, set_default

_NOTE = "---\ntitle: {title}\n---\n{word}\n"
_SUPPORT_NOTE = _NOTE.format(title="Guide", word="supportword")


# Fixtures and helpers.


@pytest.fixture
def vaults_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The base folder for vaults created in the app, set before the app
    is built: request it before `client`."""
    base = tmp_path / "vaults"
    base.mkdir()
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(base))
    return base


@pytest.fixture
def admin(vaults_dir: Path, client: TestClient) -> TestClient:
    """`client` signed in as the first account, an admin."""
    del vaults_dir
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


@pytest.fixture
def hold_indexing(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Keep every runtime vault's first index build waiting until the
    returned event is set (or the build is told to stop)."""
    release = threading.Event()
    real = indexer.rebuild_index

    def held(*args: Any, **kwargs: Any) -> None:
        while not release.is_set() and not kwargs["stop"].is_set():
            time.sleep(0.01)
        real(*args, **kwargs)

    monkeypatch.setattr(runtime_vaults, "rebuild_index", held)
    yield release
    release.set()


def _state(client: TestClient) -> State:
    return cast(FastAPI, client.app).state


def _write_note(folder: Path, name: str, content: str = _SUPPORT_NOTE) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(content, encoding="utf-8")


def _wait_for(check: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    pytest.fail("condition not met before timeout")


def _listing(
    client: TestClient, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    response = client.get("/api/vaults", headers=headers)
    assert response.status_code == 200, response.text
    assert isinstance(response.json(), list)
    return {vault["name"]: vault for vault in response.json()}


def _status(client: TestClient, name: str) -> str | None:
    vault = _listing(client).get(name)
    return None if vault is None else str(vault["status"])


def _wait_status(client: TestClient, name: str, status: str) -> None:
    _wait_for(lambda: _status(client, name) == status)


def _create(client: TestClient, name: str) -> dict[str, Any]:
    response = client.post("/api/vaults", json={"name": name})
    assert response.status_code == 201, response.text
    return dict(response.json())


def _create_ready(client: TestClient, name: str) -> dict[str, Any]:
    created = _create(client, name)
    _wait_status(client, name, "ready")
    return created


def _search(client: TestClient, vault: str, word: str) -> list[str]:
    response = client.get(f"/api/v/{vault}/search", params={"q": word})
    assert response.status_code == 200, response.text
    return [note["path"] for note in response.json()]


def _rules(client: TestClient, vault: str) -> list[tuple[int, str]]:
    with _state(client).auth_db.reading() as conn:
        rows = conn.execute(
            "SELECT vault_rules.user_id, vault_rules.role FROM vault_rules"
            " JOIN vaults ON vaults.id = vault_rules.vault_id"
            " WHERE vaults.key = %s"
            " AND (vaults.removed_at IS NULL OR vaults.source = 'runtime')"
            " ORDER BY vault_rules.user_id",
            (vault,),
        ).fetchall()
    return [(row["user_id"], row["role"]) for row in rows]


def _put_rule(client: TestClient, user_id: int, vault: str, role: str) -> None:
    response = client.put(f"/api/vault-rules/{user_id}/{vault}", json={"role": role})
    assert response.status_code == 200, response.text


def _account_id(client: TestClient, username: str) -> int:
    accounts = client.get("/api/accounts").json()
    return int(next(a["id"] for a in accounts if a["username"] == username))


def _index_files(folder: Path) -> list[Path]:
    index = folder / ".cerebrum" / "index.sqlite3"
    return [
        path for path in folder.glob(".cerebrum/*") if path.name.startswith(index.name)
    ]


def _run_app[T](
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Callable[[FastAPI], Awaitable[T]],
) -> T:
    """Run `scenario` inside the app's real lifespan on one event loop,
    calling the lifecycle functions directly. Shutdown has run on return."""
    set_test_app_env(vault, monkeypatch)

    async def main() -> T:
        app = create_app()
        async with app.router.lifespan_context(app):
            return await scenario(app)

    try:
        return asyncio.run(main())
    finally:
        get_settings.cache_clear()


async def _until(check: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        await asyncio.sleep(0.02)
    pytest.fail("condition not met before timeout")


def _ready(app: FastAPI, name: str) -> Callable[[], bool]:
    return lambda: name in app.state.vaults and app.state.vaults[name].status == "ready"


_CALLER = Caller(user_id="1")


# The registry swap (the execution note).


def test_the_registry_can_be_iterated_while_vaults_are_added_and_removed(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir

    async def scenario(app: FastAPI) -> int:
        auth_db = app.state.auth_db
        finished = False
        seen = 0

        async def lifecycle() -> None:
            nonlocal finished
            for round_ in range(5):
                name = f"alpha{round_}"
                await create_vault(app, auth_db, _CALLER, name)
                await asyncio.sleep(0)
                await remove_vault(app, auth_db, name)
            finished = True

        async def iterate() -> None:
            nonlocal seen
            while not finished:
                # Hold one registry across yields, as a request resolving a
                # vault does: in-place changes would raise here.
                registry = app.state.vaults
                for runtime in registry.values():
                    assert runtime.config.name
                    seen += 1
                    await asyncio.sleep(0)
                await asyncio.sleep(0)

        await asyncio.gather(lifecycle(), iterate())
        return seen

    assert _run_app(vault, monkeypatch, scenario) > 0


def test_listing_never_fails_while_vaults_are_created_and_removed(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir

    async def scenario(app: FastAPI) -> int:
        auth_db = app.state.auth_db
        admin_id, _ = add_accounts(auth_db)
        caller = Caller(user_id=admin_id)
        finished = False
        listings = 0

        async def lifecycle() -> None:
            nonlocal finished
            for round_ in range(5):
                name = f"beta{round_}"
                await create_vault(app, auth_db, caller, name)
                await remove_vault(app, auth_db, name)
            finished = True

        async def list_in_threads() -> None:
            nonlocal listings
            while not finished:
                listed = await asyncio.to_thread(
                    lambda: vaults_for(auth_db, caller, app.state.vaults)
                )
                assert listed[0].is_default
                listings += 1

        await asyncio.gather(lifecycle(), list_in_threads())
        return listings

    assert _run_app(vault, monkeypatch, scenario) > 0


def test_two_creates_at_once_both_end_up_in_the_registry(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir

    async def scenario(app: FastAPI) -> list[str]:
        await asyncio.gather(
            create_vault(app, app.state.auth_db, _CALLER, "alpha"),
            create_vault(app, app.state.auth_db, _CALLER, "beta"),
        )
        await _until(lambda: _ready(app, "alpha")() and _ready(app, "beta")())
        return list(app.state.vaults)

    assert _run_app(vault, monkeypatch, scenario) == ["default", "alpha", "beta"]


# Creating (AE5).


def test_creating_over_a_folder_with_notes_adopts_it_and_indexes_in_the_background(
    admin: TestClient, vaults_dir: Path, hold_indexing: threading.Event
) -> None:
    _write_note(vaults_dir / "support", "guide.md")

    response = admin.post("/api/vaults", json={"name": "support"})

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["adopted"] is True
    assert (created["vault"]["name"], created["vault"]["status"]) == (
        "support",
        "indexing",
    )
    assert created["vault"]["ok"] is True
    assert created["vault"]["source"] == "runtime"
    # The admin who creates it acts as its owner.
    assert created["vault"]["role"] == "owner"
    assert _status(admin, "support") == "indexing"
    assert _search(admin, "support", "supportword") == []

    hold_indexing.set()
    _wait_status(admin, "support", "ready")

    assert _search(admin, "support", "supportword") == ["guide.md"]
    assert _listing(admin)["support"]["ok"] is True


def test_a_note_saved_while_a_vault_indexes_is_kept(
    admin: TestClient, vaults_dir: Path, hold_indexing: threading.Event
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    _create(admin, "support")

    saved = admin.put(
        "/api/v/support/notes/saved.md", content="---\ntitle: Saved\n---\nsavedword\n"
    )
    assert saved.status_code in (200, 201), saved.text
    assert _search(admin, "support", "savedword") == ["saved.md"]

    hold_indexing.set()
    _wait_status(admin, "support", "ready")

    assert sorted(_search(admin, "support", "supportword")) == ["guide.md"]
    assert _search(admin, "support", "savedword") == ["saved.md"]
    assert (vaults_dir / "support" / "saved.md").is_file()


def test_creating_a_fresh_name_makes_an_empty_folder(
    admin: TestClient, vaults_dir: Path
) -> None:
    created = _create(admin, "fresh")

    assert created["adopted"] is False
    assert (vaults_dir / "fresh").is_dir()
    _wait_status(admin, "fresh", "ready")
    assert admin.get("/api/v/fresh/notes").json() == []


def test_a_rule_left_under_a_name_is_gone_after_creating_it(
    admin: TestClient,
) -> None:
    """An env vault `support` that left `CEREBRUM_VAULTS` left its rule and
    its default behind; the runtime vault that takes the name is a new vault
    and gets neither."""
    db = _state(admin).auth_db
    add_rule(db, 1, "support", "read")
    add_rule(db, 1, "other", "read")
    set_default(db, "support", "read")
    old_id = run(db, "SELECT id FROM vaults WHERE key = 'support'").fetchone()[0]

    _create(admin, "support")

    assert _rules(admin, "support") == []
    assert get_vault_policy(db, "support") == VaultPolicy()
    assert _rules(admin, "other") == [(1, "read")]
    rows = run(
        db,
        "SELECT id, source, removed_at FROM vaults WHERE key = 'support' ORDER BY id",
    ).fetchall()
    assert [(row["id"] == old_id, row["source"]) for row in rows] == [
        (True, "env"),
        (False, "runtime"),
    ]
    assert rows[0]["removed_at"] is not None and rows[1]["removed_at"] is None


def test_removing_a_vault_removes_its_word_index(
    admin: TestClient, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(word_index, "FEWEST_NOTES", 1)
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    state = vaults_dir / "support" / ".cerebrum"
    words = state / "index.sqlite3-words"
    until = time.monotonic() + 10
    while not list(words.glob("*/meta.json")) and time.monotonic() < until:
        time.sleep(0.05)
    assert list(words.glob("*/meta.json"))
    assert _search(admin, "support", "supportword") == ["guide.md"]

    assert admin.delete("/api/vaults/support").status_code == 204

    assert not words.exists()
    assert not (state / "index.sqlite3").exists()
    assert (vaults_dir / "support" / "guide.md").is_file()


def test_removing_and_restoring_keeps_the_same_identity(
    admin: TestClient, vaults_dir: Path
) -> None:
    del vaults_dir
    _create_ready(admin, "support")
    sign_up_member(admin)
    member_id = _account_id(admin, "member")
    _put_rule(admin, member_id, "support", "read")
    db = _state(admin).auth_db
    before = run(db, "SELECT id FROM vaults WHERE key = 'support'").fetchall()

    assert admin.delete("/api/vaults/support").status_code == 204
    assert admin.post("/api/vaults/support/restore").status_code == 200

    assert run(db, "SELECT id FROM vaults WHERE key = 'support'").fetchall() == before
    assert len(before) == 1
    assert _rules(admin, "support") == [(member_id, "read")]


def test_creating_records_who_created_the_vault(admin: TestClient) -> None:
    _create(admin, "alpha")

    row = run(
        _state(admin).auth_db,
        "SELECT users.username, vaults.removed_at, vaults.source FROM vaults"
        " JOIN users ON users.id = vaults.created_by WHERE vaults.key = 'alpha'",
    ).fetchone()

    assert (row[0], row[1], row[2]) == ("mcp-test-user", None, "runtime")


@pytest.mark.parametrize(
    ("name", "status", "fragment"),
    [
        ("Bad Name", 400, "must be lowercase"),
        ("default", 409, "main vault"),
    ],
)
def test_create_refuses_a_bad_or_taken_name(
    admin: TestClient, name: str, status: int, fragment: str
) -> None:
    response = admin.post("/api/vaults", json={"name": name})

    assert response.status_code == status
    assert fragment in response.json()["detail"]


def test_create_refuses_a_name_already_used_by_a_runtime_vault(
    admin: TestClient,
) -> None:
    _create(admin, "alpha")

    response = admin.post("/api/vaults", json={"name": "alpha"})

    assert response.status_code == 409
    assert "already used" in response.json()["detail"]


def test_create_refuses_a_folder_that_fails_the_check_with_the_reason(
    admin: TestClient, vaults_dir: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (vaults_dir / "linked").symlink_to(elsewhere, target_is_directory=True)

    response = admin.post("/api/vaults", json={"name": "linked"})

    assert response.status_code == 400
    assert "symbolic link" in response.json()["detail"]
    assert "linked" not in _listing(admin)
    assert admin.get("/api/vaults/removed").json() == []


def test_create_is_refused_when_the_base_folder_is_blank(
    client: TestClient,
) -> None:
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})

    response = client.post("/api/vaults", json={"name": "alpha"})

    assert response.status_code == 409
    assert "CEREBRUM_VAULTS_DIR" in response.json()["detail"]


# Removing and restoring (AE6).


def test_removing_keeps_the_folder_and_rules_and_ends_access(
    admin: TestClient, vaults_dir: Path
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    member = sign_up_member(admin)
    member_id = _account_id(admin, "member")
    _put_rule(admin, member_id, "support", "read")
    assert admin.get("/api/v/support/notes", headers=member).status_code == 200
    assert _index_files(vaults_dir / "support")

    response = admin.delete("/api/vaults/support")

    assert response.status_code == 204
    assert (vaults_dir / "support" / "guide.md").read_text() == _SUPPORT_NOTE
    assert _rules(admin, "support") == [(member_id, "read")]
    assert _index_files(vaults_dir / "support") == []
    assert admin.get("/api/v/support/notes").status_code == 404
    assert admin.get("/api/v/support/notes", headers=member).status_code == 404
    assert "support" not in _listing(admin)
    assert admin.get("/api/vaults/removed").json()[0]["name"] == "support"
    again = admin.post("/api/vaults", json={"name": "support"})
    assert again.status_code == 409
    assert "restore it instead" in again.json()["detail"]


def test_restoring_brings_back_the_notes_and_the_access(
    admin: TestClient, vaults_dir: Path
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    member = sign_up_member(admin)
    _put_rule(admin, _account_id(admin, "member"), "support", "read")
    assert admin.delete("/api/vaults/support").status_code == 204

    response = admin.post("/api/vaults/support/restore")

    assert response.status_code == 200, response.text
    assert response.json()["adopted"] is True
    assert response.json()["vault"]["name"] == "support"
    _wait_status(admin, "support", "ready")
    assert _search(admin, "support", "supportword") == ["guide.md"]
    assert admin.get("/api/v/support/notes", headers=member).status_code == 200
    assert admin.get("/api/vaults/removed").json() == []


def test_restoring_after_the_folder_was_deleted_starts_it_empty(
    admin: TestClient, vaults_dir: Path
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    assert admin.delete("/api/vaults/support").status_code == 204
    shutil.rmtree(vaults_dir / "support")

    response = admin.post("/api/vaults/support/restore")

    assert response.status_code == 200, response.text
    assert response.json()["adopted"] is False
    assert (vaults_dir / "support").is_dir()
    _wait_status(admin, "support", "ready")
    assert admin.get("/api/v/support/notes").json() == []


def test_restore_is_refused_when_the_folder_fails_the_check(
    admin: TestClient, vaults_dir: Path, tmp_path: Path
) -> None:
    _create_ready(admin, "support")
    assert admin.delete("/api/vaults/support").status_code == 204
    shutil.rmtree(vaults_dir / "support")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (vaults_dir / "support").symlink_to(elsewhere, target_is_directory=True)

    response = admin.post("/api/vaults/support/restore")

    assert response.status_code == 409
    assert "symbolic link" in response.json()["detail"]
    assert [v["name"] for v in admin.get("/api/vaults/removed").json()] == ["support"]


def test_restore_refuses_an_unknown_name_and_a_vault_that_is_not_removed(
    admin: TestClient,
) -> None:
    _create(admin, "alpha")

    assert admin.post("/api/vaults/nobody/restore").status_code == 404
    assert admin.post("/api/vaults/alpha/restore").status_code == 409


def test_removing_an_unknown_vault_is_a_404(admin: TestClient) -> None:
    assert admin.delete("/api/vaults/nobody").status_code == 404


@pytest.fixture
def work_vault(vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An env vault `work` next to the main vault. Request it before
    `client`."""
    del vaults_dir
    return extra_vaults_env(vault, monkeypatch, names=("work",))["work"]


def test_removing_the_main_vault_or_an_env_vault_is_a_400(
    work_vault: Path, client: TestClient
) -> None:
    del work_vault
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})

    for name in ("default", "work"):
        response = client.delete(f"/api/vaults/{name}")
        assert response.status_code == 400, name
        assert "created in the app" in response.json()["detail"]

    assert set(_listing(client)) == {"default", "work"}


def test_a_removal_during_indexing_stops_the_rebuild_and_answers_fast(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(100):
        _write_note(vaults_dir / "support", f"n{number}.md")
    calls: list[str] = []
    real_parse = indexer.parse_note

    # The rescan reads and parses each note before writing it in a batch.
    def slow_parse(*args: Any, **kwargs: Any) -> Any:
        calls.append("parse")
        time.sleep(0.1)
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(indexer, "parse_note", slow_parse)

    async def scenario(app: FastAPI) -> float:
        await create_vault(app, app.state.auth_db, _CALLER, "support")
        await _until(lambda: bool(calls))
        started = time.monotonic()
        await remove_vault(app, app.state.auth_db, "support")
        return time.monotonic() - started

    elapsed = _run_app(vault, monkeypatch, scenario)

    assert elapsed < 3
    assert len(calls) < 100


def test_a_request_holding_a_vault_removed_under_it_finishes_without_error(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_note(vaults_dir / "support", "guide.md")

    async def scenario(app: FastAPI) -> tuple[int, list[str]]:
        auth_db = app.state.auth_db
        admin_id, _ = add_accounts(auth_db)
        caller = Caller(user_id=admin_id)
        await create_vault(app, auth_db, caller, "support")
        await _until(_ready(app, "support"))
        # A request that resolved the vault, then pauses before its query.
        old_registry = app.state.vaults
        held = access_vault(app.state, auth_db, caller, "support", "read")
        await remove_vault(app, auth_db, "support")
        await asyncio.sleep(0)
        notes = [note.path for note in list_notes(held.runtime.index)]
        stale = State()
        stale.default_vault = "default"
        stale.vaults = old_registry
        with pytest.raises(VaultNotFoundError):
            access_vault(stale, auth_db, caller, "support", "read")
        with pytest.raises(VaultNotFoundError):
            access_vault(app.state, auth_db, caller, "support", "read")
        return len(notes), notes

    assert _run_app(vault, monkeypatch, scenario) == (1, ["guide.md"])


# Permissions.


def test_a_non_admin_is_refused_every_lifecycle_route(
    admin: TestClient,
) -> None:
    _create(admin, "alpha")
    member = sign_up_member(admin)

    responses = [
        admin.post("/api/vaults", headers=member, json={"name": "beta"}),
        admin.delete("/api/vaults/alpha", headers=member),
        admin.post("/api/vaults/alpha/restore", headers=member),
        admin.get("/api/vaults/removed", headers=member),
    ]

    assert [r.status_code for r in responses] == [403, 403, 403, 403]
    assert set(_listing(admin)) == {"default", "alpha"}


def test_an_admins_read_only_token_is_refused_every_lifecycle_route(
    admin: TestClient,
) -> None:
    created = admin.post("/api/tokens", json={"name": "ro", "read_only": True})
    headers = {"Authorization": f"Bearer {created.json()['token']}"}

    assert admin.get("/api/vaults/removed", headers=headers).status_code == 403
    assert (
        admin.post("/api/vaults", headers=headers, json={"name": "beta"}).status_code
        == 403
    )
    assert admin.delete("/api/vaults/beta", headers=headers).status_code == 403
    assert admin.post("/api/vaults/beta/restore", headers=headers).status_code == 403


# What a vault reports.


def test_source_and_the_unavailable_reason_follow_the_caller(
    work_vault: Path, client: TestClient, tmp_path: Path
) -> None:
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    _create_ready(client, "alpha")
    member = sign_up_member(client)
    _put_rule(client, _account_id(client, "member"), "work", "read")
    work_vault.rename(tmp_path / "gone")

    as_admin = _listing(client)
    as_member = _listing(client, member)

    assert {name: v["source"] for name, v in as_admin.items()} == {
        "default": "env",
        "work": "env",
        "alpha": "runtime",
    }
    assert as_admin["work"]["status"] == "unavailable"
    assert as_admin["work"]["ok"] is False
    assert "missing" in as_admin["work"]["unavailable_reason"]
    assert as_admin["alpha"]["unavailable_reason"] is None
    assert set(as_member) == {"default", "work"}
    assert as_member["work"]["status"] == "unavailable"
    assert as_member["work"]["unavailable_reason"] is None


# Restart.


def test_a_restart_keeps_created_vaults_and_removed_names(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        _create_ready(client, "support")
        _create_ready(client, "other")
        assert client.delete("/api/vaults/other").status_code == 204

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        assert list(_listing(client)) == ["default", "support"]
        assert _listing(client)["support"]["source"] == "runtime"
        assert [v["name"] for v in client.get("/api/vaults/removed").json()] == [
            "other"
        ]
        again = client.post("/api/vaults", json={"name": "other"})
        assert again.status_code == 409
        assert "restore it instead" in again.json()["detail"]
        assert _search(client, "support", "supportword") == ["guide.md"]
        assert client.put("/api/v/support/notes/new.md", content="x").status_code in (
            200,
            201,
        )


def test_a_runtime_vault_whose_folder_became_a_link_starts_unavailable(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        _create_ready(client, "support")
        _create_ready(client, "other")
    (vaults_dir / "support").rename(tmp_path / "moved")
    (vaults_dir / "support").symlink_to(vaults_dir / "other", target_is_directory=True)

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        listed = _listing(client)
        refused = client.put("/api/v/support/notes/x.md", content="x")
        runtime = _state(client).vaults["support"]

        assert [(v["name"], v["status"]) for v in listed.values()] == [
            ("default", "ready"),
            ("support", "unavailable"),
            ("other", "ready"),
        ]
        assert "symbolic link" in listed["support"]["unavailable_reason"]
        assert refused.status_code == 404
        assert (runtime.watcher_task, runtime.backstop_task) == (None, None)
        assert client.get("/api/health").json()["status"] == "degraded"


def test_a_runtime_vault_nested_on_the_host_is_marked_unavailable_not_refused(
    tmp_path: Path,
) -> None:
    def runtime(name: str, *, source: str) -> VaultRuntime:
        root = tmp_path / name
        root.mkdir()
        return VaultRuntime(
            config=replace(vault_config(name, is_default=name == "main"), root=root),
            index=connect_in_memory(),
            pending_renames=PendingRenameCache(window_seconds=30),
            source=source,  # type: ignore[arg-type]
        )

    main, extra, nested = (
        runtime("main", source="env"),
        runtime("work", source="env"),
        runtime("support", source="runtime"),
    )
    inode = nested.config.root.stat()
    vaults = {"main": main, "work": extra, "support": nested}
    walked: dict[str, set[tuple[int, int]]] = {
        "main": {(inode.st_dev, inode.st_ino)},
        "work": set(),
        "support": set(),
    }

    _refuse_vaults_nested_on_the_host(vaults, walked)

    assert nested.status == "unavailable"
    assert nested.unavailable_reason is not None
    assert "on the host" in nested.unavailable_reason
    assert main.available and extra.available
    # The same overlap between two vaults of the settings still stops startup.
    walked["main"] = {
        (extra.config.root.stat().st_dev, extra.config.root.stat().st_ino)
    }
    with pytest.raises(RuntimeError, match="on the host"):
        _refuse_vaults_nested_on_the_host(vaults, walked)


def test_an_index_failure_on_a_new_vault_reports_unavailable_and_refuses_writes(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(runtime_vaults, "rebuild_index", boom)

    _create(admin, "support")
    _wait_status(admin, "support", "unavailable")

    listed = _listing(admin)
    assert listed["support"]["ok"] is False
    assert "index" in listed["support"]["unavailable_reason"]
    assert admin.put("/api/v/support/notes/x.md", content="x").status_code == 503
    assert admin.get("/api/v/support/notes").json() == []
    runtime = _state(admin).vaults["support"]
    assert (runtime.watcher_task, runtime.backstop_task) == (None, None)
    assert admin.get("/api/notes").status_code == 200


# Activity.


@pytest.fixture
def activity_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")


def test_create_remove_and_restore_are_recorded_in_the_activity_log(
    activity_log: None, admin: TestClient, vaults_dir: Path
) -> None:
    del activity_log
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    assert admin.delete("/api/vaults/support").status_code == 204
    assert admin.post("/api/vaults/support/restore").status_code == 200

    rows = run(
        _state(admin).auth_db, "SELECT action, vault, detail FROM activity ORDER BY id"
    ).fetchall()

    assert [(r["action"], r["vault"], r["detail"]) for r in rows] == [
        ("vault-created", "support", {"adopted": True, "name": "support"}),
        ("vault-removed", "support", {"name": "support"}),
        ("vault-restored", "support", {"adopted": True, "name": "support"}),
    ]


def test_a_vault_refused_at_startup_is_not_readable_by_a_member(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        _write_note(vaults_dir / "support", "guide.md")
        _create_ready(client, "support")
        member = sign_up_member(client)
        _put_rule(client, _account_id(client, "member"), "support", "read")
        assert client.get("/api/v/support/notes", headers=member).status_code == 200
    (vaults_dir / "support").rename(tmp_path / "moved")
    (vaults_dir / "support").symlink_to(tmp_path / "moved", target_is_directory=True)

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        member = {"Authorization": member["Authorization"]}

        assert _listing(client)["support"]["status"] == "unavailable"
        for path in ("/api/v/support/notes", "/api/v/support/notes/guide.md"):
            assert client.get(path, headers=member).status_code == 404


def test_removing_a_vault_that_started_unavailable_keeps_the_other_index(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        _write_note(vaults_dir / "other", "guide.md")
        _create_ready(client, "support")
        _create_ready(client, "other")
    other_index = vaults_dir / "other" / ".cerebrum" / "index.sqlite3"
    assert other_index.is_file()
    (vaults_dir / "support").rename(vaults_dir / "moved")
    (vaults_dir / "support").symlink_to(vaults_dir / "other", target_is_directory=True)

    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers.update({"Authorization": f"Bearer {token}"})
        assert _listing(client)["support"]["status"] == "unavailable"

        assert client.delete("/api/vaults/support").status_code == 204

        assert other_index.is_file()
        assert _listing(client)["other"]["status"] == "ready"


def test_the_watcher_and_backstop_start_once_indexing_ends(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir

    async def scenario(app: FastAPI) -> VaultRuntime:
        await create_vault(app, app.state.auth_db, _CALLER, "alpha")
        await _until(_ready(app, "alpha"))
        return cast(VaultRuntime, app.state.vaults["alpha"])

    async def checked(app: FastAPI) -> tuple[bool, bool]:
        runtime = await scenario(app)
        tasks = (runtime.watcher_task, runtime.backstop_task)
        return tuple(t is not None and not t.done() for t in tasks)  # type: ignore[return-value]

    assert _run_app(vault, monkeypatch, checked) == (True, True)


def test_no_watcher_starts_for_a_new_vault_when_watching_is_off(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir
    monkeypatch.setenv("WATCHER_ENABLED", "false")

    async def scenario(app: FastAPI) -> VaultRuntime:
        await create_vault(app, app.state.auth_db, _CALLER, "alpha")
        await _until(_ready(app, "alpha"))
        return cast(VaultRuntime, app.state.vaults["alpha"])

    runtime = _run_app(vault, monkeypatch, scenario)

    assert (runtime.watcher_task, runtime.backstop_task) == (None, None)


# Shutdown.


def test_shutdown_stops_the_tasks_and_closes_every_connection(
    vault: Path, vaults_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del vaults_dir

    async def scenario(app: FastAPI) -> list[VaultRuntime]:
        auth_db = app.state.auth_db
        for name in ("alpha", "beta", "gamma"):
            await create_vault(app, auth_db, _CALLER, name)
        await _until(lambda: all(_ready(app, n)() for n in ("alpha", "beta", "gamma")))
        removed = app.state.vaults["beta"]
        await remove_vault(app, auth_db, "beta")
        return [*app.state.vaults.values(), removed]

    runtimes = _run_app(vault, monkeypatch, scenario)

    assert {r.config.name for r in runtimes} == {"default", "alpha", "gamma", "beta"}
    for runtime in runtimes:
        for task in (runtime.watcher_task, runtime.backstop_task, runtime.index_task):
            assert task is None or task.done(), runtime.config.name
        with pytest.raises(sqlite3.ProgrammingError):
            index_sql(runtime.index, "SELECT 1")


def test_shutdown_during_indexing_stops_the_build_and_closes_the_connection(
    vault: Path,
    vaults_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    hold_indexing: threading.Event,
) -> None:
    del vaults_dir, hold_indexing

    async def scenario(app: FastAPI) -> VaultRuntime:
        await create_vault(app, app.state.auth_db, _CALLER, "alpha")
        return cast(VaultRuntime, app.state.vaults["alpha"])

    runtime = _run_app(vault, monkeypatch, scenario)

    assert runtime.index_task is not None and runtime.index_task.done()
    assert (runtime.watcher_task, runtime.backstop_task) == (None, None)
    with pytest.raises(sqlite3.ProgrammingError):
        index_sql(runtime.index, "SELECT 1")
