from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cerebrum import activity, runtime_vaults
from cerebrum import main as main_module
from cerebrum.auth_db import AccountsStore
from cerebrum.index import watcher
from cerebrum.index.db import connect, list_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.main import _run_backstop_rescan, create_app
from cerebrum.settings import Settings, get_settings
from tests.accounts_sql import run
from tests.index_support import index_sql
from tests.mcp_test_support import (
    issue_test_access_token,
    mcp_test_client,
    set_test_app_env,
)


def _wait_until(check, timeout: float = 5.0, interval: float = 0.05) -> None:
    """Sync-world equivalent of test_watcher.py's `_wait_until` -- polls
    `check` (a plain callable, not a coroutine) until it passes or the
    timeout expires, since these tests drive the app through a synchronous
    `TestClient`, not `asyncio.run`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(interval)
    pytest.fail("condition not met before timeout")


def _wait_for_watcher(folder: Path, index_path: Path) -> None:
    """Until the watcher of `folder` sees changes. Its task runs before that,
    and a change made in between is seen only by the next rescan."""
    probe = folder / "probe.md"

    def seen() -> bool:
        probe.write_text(f"{time.monotonic()}", encoding="utf-8")
        return "probe.md" in _indexed_paths(index_path)

    # Slower than the debounce, which waits for a pause between changes.
    _wait_until(seen, interval=0.2)
    probe.unlink()
    _wait_until(lambda: "probe.md" not in _indexed_paths(index_path))


def _settings(vault: Path, **overrides: object) -> Settings:
    return Settings(
        auth_jwt_secret="x" * 32,
        auth_setup_token="y" * 32,
        cerebrum_vault_path=vault,
        **overrides,  # type: ignore[arg-type]
    )


def test_watcher_task_indexes_externally_written_file(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Happy path (R3): with watcher_enabled=True (default), `lifespan()`
    actually starts a live `watch_vault` task, not just imports it -- a
    file written directly to disk (not through the API) shows up in
    `GET /api/notes` without a restart. Integration-level complement to
    U3's unit-level `test_watcher.py` tests, which exercise `watch_vault`
    in isolation rather than through the app's own startup path."""
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        headers = {"Authorization": f"Bearer {token}"}
        _wait_for_watcher(vault, vault / ".cerebrum" / "index.sqlite3")

        (vault / "external.md").write_text(
            "---\ntitle: External\n---\nbody", encoding="utf-8"
        )

        def check() -> bool:
            response = client.get("/api/notes", headers=headers)
            return response.status_code == 200 and any(
                note["path"] == "external.md" for note in response.json()
            )

        _wait_until(check)


def test_watcher_shares_one_pending_rename_cache_through_real_lifespan_wiring(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Integration (R9, found missing in code review): every existing
    cross-window test calls apply_watch_batch/rebuild_index directly with
    a manually-shared PendingRenameCache -- none of them prove that
    lifespan() itself actually constructs and shares ONE instance between
    the real watch_vault and _run_backstop_rescan tasks. This drives the
    real app: a note is deleted, then (after the debounce window has
    elapsed, well within the default 30s pairing window) a differently-
    named file with identical content appears -- proving the two live
    background tasks started by lifespan() cooperate through one shared
    cache, not just that the underlying functions can when handed one
    directly."""
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        headers = {"Authorization": f"Bearer {token}"}
        _wait_for_watcher(vault, vault / ".cerebrum" / "index.sqlite3")

        (vault / "linker.md").write_text(
            "---\ntitle: Linker\n---\nSee [Old](old.md).", encoding="utf-8"
        )
        (vault / "old.md").write_text("shared body", encoding="utf-8")

        def indexed(path: str) -> bool:
            response = client.get("/api/notes", headers=headers)
            return response.status_code == 200 and any(
                note["path"] == path for note in response.json()
            )

        _wait_until(lambda: indexed("linker.md") and indexed("old.md"))

        (vault / "old.md").unlink()
        _wait_until(lambda: not indexed("old.md"))

        (vault / "new.md").write_text("shared body", encoding="utf-8")
        _wait_until(lambda: indexed("new.md"))

        response = client.get("/api/notes/linker.md", headers=headers)
        assert response.status_code == 200
        assert "[Old](new.md)" in response.json()["content"]


def test_watcher_disabled_does_not_index_externally_written_file(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configuration: `watcher_enabled=False` starts the app with neither
    background task running -- verified by the absence of the effect the
    happy-path test above checks for."""
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        headers = {"Authorization": f"Bearer {token}"}

        (vault / "external.md").write_text("body", encoding="utf-8")

        # No reasonable wait should ever make this appear; give it
        # comfortably longer than the happy-path test's debounce window,
        # then assert it never landed.
        time.sleep(1.0)
        response = client.get("/api/notes", headers=headers)
        assert response.status_code == 200
        assert response.json() == []


def test_backstop_rescan_indexes_externally_written_file(
    vault: Path, db: IndexFile
) -> None:
    """Backstop rescan (R4): calling `_run_backstop_rescan` directly with a
    short interval (rather than sleeping the real 300s default) picks up a
    file written straight to disk, exercising the backstop path on its
    own, independent of the live watcher."""
    settings = _settings(vault, watcher_backstop_interval_seconds=1)

    async def run() -> None:
        task = asyncio.create_task(_run_backstop_rescan(db, vault, settings))
        try:
            (vault / "a.md").write_text("content", encoding="utf-8")
            await asyncio.sleep(1.5)
            assert [note.path for note in list_notes(db)] == ["a.md"]
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_watcher_task_creation_failure_still_starts_app(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Graceful degradation -- the *minor* defensive backstop from the
    Approach's step 3, NOT the same protection
    `test_mcp_mount.py::test_lifespan_teardown_on_startup_failure` proves
    for `rebuild_index`. That test proves the `AsyncExitStack` unwinds
    correctly when a startup step raises; this proves the opposite: a
    failure constructing the watcher/backstop tasks is swallowed so the
    app keeps starting at all. R4's actual, primary protection (a
    missing/unreadable vault path) lives inside `watch_vault`'s own
    `awatch()` error handling, already covered by `test_watcher.py`, not
    here."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("watcher task creation boom")

    monkeypatch.setattr(main_module, "watch_vault", _boom)

    with (
        caplog.at_level(logging.WARNING, logger="cerebrum.main"),
        mcp_test_client(vault, monkeypatch) as client,
    ):
        assert client.get("/api/health").status_code == 200
        # The main vault's index still functions -- proves the failure was
        # contained to watcher-task startup, not the whole lifespan.
        app_state = client.app.state
        index_sql(app_state.vaults[app_state.default_vault].index, "SELECT 1")
    assert "watcher task creation boom" in caplog.text


def test_backstop_rescan_survives_iteration_failure(
    vault: Path,
    db: IndexFile,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """KTD9's core guarantee: one `rebuild_index` failure inside a single
    backstop iteration must not permanently kill the backstop task -- a
    subsequent tick still calls `rebuild_index` again rather than the loop
    (and the task) dying outright."""
    calls: list[int] = []
    real_rebuild_index = main_module.rebuild_index

    def flaky_rebuild_index(
        conn: IndexFile,
        vault_root: Path,
        pending_renames: object = None,
        **_kwargs: object,
    ) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        real_rebuild_index(conn, vault_root, pending_renames)

    monkeypatch.setattr(main_module, "rebuild_index", flaky_rebuild_index)
    settings = _settings(vault, watcher_backstop_interval_seconds=1)

    async def run() -> None:
        task = asyncio.create_task(_run_backstop_rescan(db, vault, settings))
        try:
            with caplog.at_level(logging.WARNING, logger="cerebrum.main"):
                await asyncio.sleep(2.5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())

    assert len(calls) >= 2
    assert "backstop rescan iteration failed" in caplog.text


def test_shutdown_cancels_and_awaits_both_tasks(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    recwarn: pytest.WarningsRecorder,
) -> None:
    """Shutdown: after the `TestClient` context exits, both the watcher and
    backstop tasks are finished (no dangling tasks) and neither leaves an
    unretrieved exception behind -- the `asyncio.gather(...,
    return_exceptions=True)` shutdown path (KTD9) already consumed
    whatever each task raised."""
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")

    created_tasks: list[asyncio.Task[None]] = []
    real_create_task = asyncio.create_task

    def recording_create_task(
        coro: object, *args: object, **kwargs: object
    ) -> asyncio.Task[None]:
        task = real_create_task(coro, *args, **kwargs)  # type: ignore[arg-type]
        created_tasks.append(task)
        return task

    monkeypatch.setattr(main_module.asyncio, "create_task", recording_create_task)

    with mcp_test_client(vault, monkeypatch):
        pass

    watcher_tasks = [
        task
        for task in created_tasks
        if task.get_coro().__qualname__  # type: ignore[union-attr]
        in ("watch_vault", "_run_backstop_rescan")
    ]
    assert len(watcher_tasks) == 2
    for task in watcher_tasks:
        assert task.done()
        if task.cancelled():
            continue
        # Retrieving the result/exception here must not raise, and a task
        # that exited on its own (e.g. watch_vault noticing stop_event
        # before its cancellation lands) must have exited cleanly.
        assert task.exception() is None

    assert not any(
        "Task was destroyed but it is pending" in str(warning.message)
        for warning in recwarn.list
    )


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory permissions",
)
def test_read_only_mode_starts_on_a_vault_it_cannot_write(
    vault: Path, read_only_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del read_only_env
    (vault / "a.md").write_text("---\ntitle: A\n---\nbody", encoding="utf-8")
    vault.chmod(0o555)
    try:
        with mcp_test_client(vault, monkeypatch) as client:
            token = issue_test_access_token(client)
            headers = {"Authorization": f"Bearer {token}"}

            assert client.get("/api/health").status_code == 200
            response = client.get("/api/notes", headers=headers)
            assert [note["path"] for note in response.json()] == ["a.md"]
            state = client.app.state  # type: ignore[attr-defined]
            main = state.vaults[state.default_vault]
            assert not main.watcher_task.done()
            assert not main.backstop_task.done()
    finally:
        vault.chmod(0o755)


@pytest.mark.parametrize("read_only", [True, False])
def test_lifespan_shares_one_rename_cache_that_relinks_only_when_writable(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    read_only: bool,
) -> None:
    """The watcher and the backstop share the cache the lifespan builds, so
    its `retarget` flag is what keeps a read-only vault from being
    rewritten when an external rename arrives."""
    built: list[bool] = []

    class RecordingCache(main_module.PendingRenameCache):
        def __init__(self, window_seconds: float, *, retarget: bool = True) -> None:
            super().__init__(window_seconds, retarget=retarget)
            built.append(retarget)

    monkeypatch.setattr(main_module, "PendingRenameCache", RecordingCache)
    if read_only:
        state = tmp_path / "state"
        monkeypatch.setenv("CEREBRUM_VAULT_READ_ONLY", "true")
        monkeypatch.setenv("CEREBRUM_INDEX_PATH", str(state / "index.sqlite3"))
        monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(state / "auth.sqlite3"))

    with mcp_test_client(vault, monkeypatch) as client:
        assert client.get("/api/health").status_code == 200

    assert built == [not read_only]


def test_read_only_mode_does_not_create_a_missing_vault(
    tmp_path: Path, read_only_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del read_only_env
    missing = tmp_path / "missing-vault"
    with mcp_test_client(missing, monkeypatch) as client:
        assert client.get("/api/health").status_code == 503
    assert not missing.exists()


def test_read_only_mode_refuses_to_start_with_the_index_in_the_vault(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # conftest leaves both state paths blank: inside the vault.
    monkeypatch.setenv("CEREBRUM_VAULT_READ_ONLY", "true")
    with (
        pytest.raises(ValidationError, match="CEREBRUM_INDEX_PATH"),
        mcp_test_client(vault, monkeypatch),
    ):
        pass


# Several vaults: each one gets its own index, watcher and backstop.


def _indexed_paths(index_path: Path) -> list[str]:
    """The note paths in the index at `index_path`, read on a connection
    of its own so the test never shares the lifespan's."""
    conn = connect(index_path)
    try:
        return [note.path for note in list_notes(conn)]
    finally:
        conn.close()


def _set_extra_vaults(
    monkeypatch: pytest.MonkeyPatch, vaults: list[dict[str, object]]
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(vaults, default=str))


def test_each_vault_gets_its_own_index_and_watcher(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")
    _set_extra_vaults(monkeypatch, [{"name": "work", "path": work}])

    with mcp_test_client(vault, monkeypatch) as client:
        state = client.app.state  # type: ignore[attr-defined]
        assert state.default_vault == "default"
        assert set(state.vaults) == {"default", "work"}
        main_index = vault / ".cerebrum" / "index.sqlite3"
        work_index = work / ".cerebrum" / "index.sqlite3"
        assert main_index.is_file()
        assert work_index.is_file()
        for runtime in state.vaults.values():
            assert not runtime.watcher_task.done()
            assert not runtime.backstop_task.done()

        _wait_for_watcher(work, work_index)
        (work / "plan.md").write_text("---\ntitle: Plan\n---\nbody", encoding="utf-8")
        _wait_until(lambda: "plan.md" in _indexed_paths(work_index))
        assert _indexed_paths(main_index) == []


def test_shutdown_cancels_every_vaults_tasks(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "work").mkdir()
    _set_extra_vaults(monkeypatch, [{"name": "work", "path": tmp_path / "work"}])

    with mcp_test_client(vault, monkeypatch) as client:
        runtimes = list(client.app.state.vaults.values())  # type: ignore[attr-defined]
        tasks = [
            task
            for runtime in runtimes
            for task in (runtime.watcher_task, runtime.backstop_task)
        ]
        assert len(tasks) == 4

    for task in tasks:
        assert task.done()
        if not task.cancelled():
            assert task.exception() is None


def test_read_only_extra_vault_rename_leaves_linking_notes_alone(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    linker = "---\ntitle: Linker\n---\nSee [Old](old.md).\n"
    (archive / "linker.md").write_text(linker, encoding="utf-8")
    (archive / "old.md").write_text("shared body", encoding="utf-8")
    archive_index = tmp_path / "state" / "archive.sqlite3"
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")
    _set_extra_vaults(
        monkeypatch,
        [
            {
                "name": "archive",
                "path": archive,
                "read_only": True,
                "index_path": archive_index,
            }
        ],
    )

    with mcp_test_client(vault, monkeypatch) as client:
        runtime = client.app.state.vaults["archive"]  # type: ignore[attr-defined]
        assert runtime.pending_renames.retarget is False
        assert sorted(_indexed_paths(archive_index)) == ["linker.md", "old.md"]

        _wait_for_watcher(archive, archive_index)
        (archive / "old.md").unlink()
        _wait_until(lambda: "old.md" not in _indexed_paths(archive_index))
        (archive / "new.md").write_text("shared body", encoding="utf-8")
        _wait_until(lambda: "new.md" in _indexed_paths(archive_index))

    assert (archive / "linker.md").read_text(encoding="utf-8") == linker


def test_missing_read_only_extra_vault_is_not_created_and_still_starts(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    archive = tmp_path / "archive"
    _set_extra_vaults(
        monkeypatch,
        [
            {
                "name": "archive",
                "path": archive,
                "read_only": True,
                "index_path": tmp_path / "state" / "archive.sqlite3",
            }
        ],
    )

    with (
        caplog.at_level(logging.WARNING, logger="cerebrum.main"),
        mcp_test_client(vault, monkeypatch) as client,
    ):
        assert client.get("/api/health").json()["status"] == "degraded"
    assert not archive.exists()
    assert "'archive'" in caplog.text


def test_missing_writable_extra_vault_is_not_created_and_still_starts(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Its index defaults to `<work>/.cerebrum/`, which must not create the
    # folder either: an unmounted bind mount would otherwise gain a folder
    # inside the container whose notes are lost on recreate.
    work = tmp_path / "work"
    monkeypatch.setenv("WATCHER_BACKSTOP_INTERVAL_SECONDS", "1")
    _set_extra_vaults(monkeypatch, [{"name": "work", "path": work}])

    with (
        caplog.at_level(logging.WARNING, logger="cerebrum.main"),
        mcp_test_client(vault, monkeypatch) as client,
    ):
        runtime = client.app.state.vaults["work"]  # type: ignore[attr-defined]
        assert client.get("/api/health").status_code == 200
        # No live watcher on a missing folder; the backstop idles until
        # the folder appears, then indexes it.
        assert runtime.watcher_task is None
        time.sleep(0.2)
        assert not runtime.backstop_task.done()
        assert not work.exists()

        work.mkdir()
        (work / "plan.md").write_text("---\ntitle: Plan\n---\nbody", encoding="utf-8")
        _wait_until(lambda: [n.path for n in list_notes(runtime.index)] == ["plan.md"])
    assert sum("'work'" in record.getMessage() for record in caplog.records) == 1


@pytest.mark.parametrize("target", ["sub/work", ""], ids=["nested", "same"])
def test_vaults_nested_on_the_host_refuse_to_start(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """Two bind mounts (`~/notes/work` and `~/notes`, or one folder twice)
    can nest on the host while their container paths don't, which the
    settings can't see. A symlink made after the settings are checked
    stands in for that."""
    (vault / "sub" / "work").mkdir(parents=True)
    work = tmp_path / "work"
    _set_extra_vaults(monkeypatch, [{"name": "work", "path": work}])
    set_test_app_env(vault, monkeypatch)
    try:
        app = create_app()
        work.symlink_to(vault / target, target_is_directory=True)
        # Raised inside the MCP session manager's task group, which wraps
        # it (see test_mcp_mount.py).
        with pytest.raises(ExceptionGroup) as exc_info, TestClient(app):
            pass
    finally:
        get_settings.cache_clear()
    assert exc_info.group_contains(
        RuntimeError, match=r"vault '(default|work)' .* vault '(default|work)'"
    )


@pytest.mark.parametrize("step", ["open", "build"])
def test_a_vault_nested_on_the_host_in_an_unavailable_vault_refuses_to_start(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """An extra vault whose index failed to open is never scanned, and one
    whose build fails only fails after the check, but either way its
    folder is still on disk, so another vault inside it would still show
    its notes twice: startup walks its folders all the same. A hidden
    folder is left out, as the scan leaves it out."""
    work = tmp_path / "work"
    (work / "sub" / "team").mkdir(parents=True)
    (work / ".hidden" / "team").mkdir(parents=True)
    team = tmp_path / "team"
    _set_extra_vaults(
        monkeypatch, [{"name": "work", "path": work}, {"name": "team", "path": team}]
    )
    set_test_app_env(vault, monkeypatch)
    work_root = work.resolve()
    if step == "open":
        real_open = main_module._open_index  # pylint: disable=protected-access

        def open_index(config, folder_exists):  # type: ignore[no-untyped-def]
            if config.root.resolve() == work_root:
                raise sqlite3.OperationalError("unable to open database file")
            return real_open(config, folder_exists)

        monkeypatch.setattr(main_module, "_open_index", open_index)
    else:
        real_rebuild = runtime_vaults.rebuild_index

        def rebuild(conn, root, *args, **kwargs):  # type: ignore[no-untyped-def]
            if root.resolve() == work_root:
                raise sqlite3.DatabaseError("database disk image is malformed")
            real_rebuild(conn, root, *args, **kwargs)

        monkeypatch.setattr(runtime_vaults, "rebuild_index", rebuild)

    def start(target: str) -> list[str]:
        """The nesting refusals startup raised with `team` -> `work/target`."""
        app = create_app()
        team.symlink_to(work / target, target_is_directory=True)
        try:
            with TestClient(app):
                return []
        except ExceptionGroup as group:
            matched, _ = group.split(RuntimeError)
            return [str(exc) for exc in _leaves(matched)]
        finally:
            team.unlink()
            get_settings.cache_clear()

    assert start(".hidden/team") == []
    refusals = start("sub/team")
    assert len(refusals) == 1
    assert re.search(r"vault 'team' .* vault 'work'", refusals[0])


def _leaves(group: BaseExceptionGroup[BaseException] | None) -> list[BaseException]:
    if group is None:
        return []
    return [
        leaf
        for exc in group.exceptions
        for leaf in (_leaves(exc) if isinstance(exc, BaseExceptionGroup) else [exc])
    ]


@pytest.mark.parametrize(
    ("module", "work"),
    [
        (watcher, "apply_watch_batch"),
        (main_module, "rebuild_index"),
        (activity, "prune_to_current_retention"),
    ],
)
def test_shutdown_waits_for_background_work_before_closing_the_databases(
    vault: Path, monkeypatch: pytest.MonkeyPatch, module: Any, work: str
) -> None:
    """Cancelling a task doesn't stop the thread its work runs in. Closing
    the connection under it crashed the process (a segmentation fault)."""
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "50")
    monkeypatch.setenv("WATCHER_BACKSTOP_INTERVAL_SECONDS", "1")
    started = threading.Event()
    finished: list[object] = []

    def slow(db: IndexFile | AccountsStore, *_a: Any, **_kw: Any) -> int:
        if not started.is_set():
            started.set()
            time.sleep(0.5)
            done = (
                run(db, "SELECT 1")
                if isinstance(db, AccountsStore)
                else index_sql(db, "SELECT 1")
            )
            finished.append(done.fetchone()[0])
        return 0

    monkeypatch.setattr(module, work, slow)
    with mcp_test_client(vault, monkeypatch):
        # Saved again and again: the watcher may not be watching yet, and
        # doesn't see a change made before it is.
        for save in range(100):
            (vault / "external.md").write_text(f"body {save}", encoding="utf-8")
            if started.wait(0.1):
                break
        assert started.is_set()

    assert finished == [1]


def test_shutdown_ends_a_rescan_in_progress_early(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHER_BACKSTOP_INTERVAL_SECONDS", "1")
    started = threading.Event()
    told: list[bool] = []

    def rescan(*_args: Any, stop: threading.Event) -> None:
        started.set()
        told.append(stop.wait(5))

    monkeypatch.setattr(main_module, "rebuild_index", rescan)
    with mcp_test_client(vault, monkeypatch):
        assert started.wait(5)

    assert told == [True]
