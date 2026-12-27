"""A vault created, restored or removed publishes its settings as one step
under the accounts lock: the row commits, then the vault joins the registry
and the snapshot follows, with no gap a settings change could slip into. A
failure before the commit leaves the database and the live snapshot as they
were."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum import runtime_vaults
from cerebrum.auth_db import AccountsStore
from cerebrum.settings_store import (
    apply_effective_settings,
    current_settings,
    resolve_effective_settings,
)
from cerebrum.vaults import VaultRuntime
from tests.accounts_sql import in_use
from tests.index_support import index_sql

# The runtime-vault tests' own fixtures, imported so pytest finds them here too.
from tests.test_runtime_vaults import (  # noqa: F401  # pylint: disable=unused-import
    admin,
    vaults_dir,
)


def _app(client: TestClient) -> FastAPI:
    return cast(FastAPI, client.app)


def _db(client: TestClient) -> AccountsStore:
    db: AccountsStore = _app(client).state.auth_db
    return db


def _store_templates_folder(client: TestClient, name: str, folder: str) -> None:
    """A templates folder saved for the live vault `name`, then the settings
    rebuilt, as the settings route does."""
    app = _app(client)
    auth_db = app.state.auth_db
    with auth_db.writing() as conn:
        vault_id = conn.execute(
            "SELECT id FROM vaults WHERE key = %s AND removed_at IS NULL", (name,)
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO vault_preferences (vault_id, templates_folder)"
            " VALUES (%s, %s)",
            (vault_id, folder),
        )
        snapshot = resolve_effective_settings(app, conn)
        auth_db.after_commit(lambda: apply_effective_settings(app, snapshot))


def _rebuild_when_the_lock_frees(app: FastAPI) -> threading.Thread:
    """A settings change on another thread: it waits for the lock, then
    resolves against whatever the registry holds by then."""

    def change() -> None:
        with app.state.auth_db.writing() as conn:
            snapshot = resolve_effective_settings(app, conn)
            apply_effective_settings(app, snapshot)

    thread = threading.Thread(target=change)
    thread.start()
    return thread


def _wrap_step(
    monkeypatch: pytest.MonkeyPatch, name: str, before: Callable[[], None]
) -> None:
    """Run `before` ahead of `runtime_vaults.<name>`, then the real one."""
    real = getattr(runtime_vaults, name)

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        before()
        return real(*args, **kwargs)

    monkeypatch.setattr(runtime_vaults, name, wrapped)


def test_a_change_between_the_commit_and_the_publish_cannot_drop_a_restored_vault(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(admin)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    _store_templates_folder(admin, "support", "tpl")
    assert admin.delete("/api/vaults/support").status_code == 204
    threads: list[threading.Thread] = []
    lock_held: list[bool] = []

    def settings_change_arrives() -> None:
        threads.append(_rebuild_when_the_lock_frees(app))

    def publishing() -> None:
        lock_held.append(in_use(app.state.auth_db))

    # The change starts as the new snapshot is applied, so it queues on the
    # lock; the registry step then runs still holding it.
    _wrap_step(monkeypatch, "apply_effective_settings", settings_change_arrives)
    _wrap_step(monkeypatch, "_publish", publishing)

    assert admin.post("/api/vaults/support/restore").status_code == 200
    for thread in threads:
        thread.join(timeout=5)

    assert lock_held == [True]
    assert not any(thread.is_alive() for thread in threads)
    assert "support" in app.state.vaults
    prefs = current_settings().for_name("support")
    assert (prefs.templates_folder.value, prefs.templates_folder.source) == (
        "tpl",
        "stored",
    )
    assert app.state.vaults["support"].config.templates_folder == "tpl"


def test_a_created_vault_joins_the_registry_under_the_lock(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(admin)
    lock_held: list[bool] = []
    _wrap_step(
        monkeypatch, "_publish", lambda: lock_held.append(in_use(app.state.auth_db))
    )

    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201

    assert lock_held == [True]
    assert current_settings().vault_ids.keys() >= {"support"}
    assert "support" in app.state.vaults


def _fail_resolving(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the tables could not be read")

    monkeypatch.setattr(runtime_vaults, "resolve_effective_settings", boom)


def _remember_runtimes(monkeypatch: pytest.MonkeyPatch) -> list[VaultRuntime]:
    opened: list[VaultRuntime] = []
    real = runtime_vaults._open_runtime  # pylint: disable=protected-access

    def remembering(*args: Any) -> VaultRuntime:
        runtime: VaultRuntime = real(*args)
        opened.append(runtime)
        return runtime

    monkeypatch.setattr(runtime_vaults, "_open_runtime", remembering)
    return opened


def test_a_restore_that_cannot_resolve_its_settings_changes_nothing(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(admin)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    assert admin.delete("/api/vaults/support").status_code == 204
    # The next request looks whether another process changed something too.
    admin.get("/api/vaults")
    before = current_settings()
    opened = _remember_runtimes(monkeypatch)
    _fail_resolving(monkeypatch)

    with pytest.raises(RuntimeError, match="could not be read"):
        admin.post("/api/vaults/support/restore")

    assert len(opened) == 1
    runtime = opened[0]
    with pytest.raises(sqlite3.ProgrammingError):
        index_sql(runtime.index, "SELECT 1")
    assert "support" not in app.state.vaults
    with _db(admin).reading() as conn:
        removed_at = conn.execute(
            "SELECT removed_at FROM vaults WHERE key = 'support'"
        ).fetchone()["removed_at"]
    assert removed_at is not None
    assert current_settings() is before
    assert not in_use(_db(admin))


def test_a_creation_that_cannot_resolve_its_settings_changes_nothing(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(admin)
    before = current_settings()
    opened = _remember_runtimes(monkeypatch)
    _fail_resolving(monkeypatch)

    with pytest.raises(RuntimeError, match="could not be read"):
        admin.post("/api/vaults", json={"name": "support"})

    assert len(opened) == 1
    runtime = opened[0]
    with pytest.raises(sqlite3.ProgrammingError):
        index_sql(runtime.index, "SELECT 1")
    assert "support" not in app.state.vaults
    with _db(admin).reading() as conn:
        rows = conn.execute("SELECT 1 FROM vaults WHERE key = 'support'")
        assert rows.fetchall() == []
    assert current_settings() is before


def test_removing_a_vault_rebuilds_the_snapshot_at_once(admin: TestClient) -> None:
    app = _app(admin)
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    _store_templates_folder(admin, "support", "tpl")
    with_support = current_settings()
    assert "support" in with_support.vault_ids

    assert admin.delete("/api/vaults/support").status_code == 204

    after = current_settings()
    assert after is not with_support
    assert after is app.state.effective_settings
    assert "support" not in after.vault_ids
    assert with_support.vault_ids["support"] not in after.vaults
