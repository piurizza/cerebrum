"""Vaults created, removed and restored while the server runs (U10, KTD11,
KTD12, KTD13, KTD16).

The registry, `app.state.vaults`, is replaced, never mutated: every change
builds a new dict and assigns it in one step, so a request or a listing
that already holds the old dict iterates it undisturbed. Create, remove
and restore each hold `app.state.vaults_lock` from copying the registry to
assigning it, so two admin actions at once cannot drop a vault.

A removed vault's index is never closed early: a request that resolved the
vault before it was removed may still read it, so it is handed to
`app.state.retired_indexes` and closed at shutdown with the rest
(`close_vault_indexes`).

Between processes the same lock is one of the system's (`_alone`), and the others
follow what one of them did (`following.py`, `follow_vaults`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI

from cerebrum.accounts.vault_identity import set_history_aside
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore, one
from cerebrum.background import run_to_end
from cerebrum.history.recorder import detach as detach_history
from cerebrum.history.worker import start_history
from cerebrum.index.db import connect, connect_in_memory
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import PendingRenameCache, rebuild_index
from cerebrum.index.version import index_is_current
from cerebrum.notes.file_lock import lower_flag, named_lock, raise_flag
from cerebrum.settings import Settings, VaultConfig, get_settings
from cerebrum.settings_store import (
    EffectiveSettings,
    apply_effective_settings,
    rebuild_effective_settings,
    resolve_effective_settings,
)
from cerebrum.vault_registry import (
    VaultRegistryError,
    check_name_free,
    check_vault_folder,
    footprints,
    validate_vault_name,
)
from cerebrum.vaults import VaultRuntime, folder_id

logger = logging.getLogger(__name__)

# Starts one vault's watcher and backstop; set on `app.state` by the
# lifespan, which knows the settings and whether the watcher is on.
StartTasks = Callable[[VaultRuntime], None]

# The least time between two starts of a vault by `reopen_vaults`.
_REOPEN_SECONDS = 10.0

NO_BASE_FOLDER = (
    "Vaults can't be created here: set CEREBRUM_VAULTS_DIR to the folder "
    "they should live in, then restart Cerebrum"
)


class RuntimeVaultError(Exception):
    """A lifecycle request that can't be done; `status_code` is the HTTP
    answer and the message says why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class RemovedVault:
    name: str
    removed_at: datetime


def runtime_config(settings: Settings, base: Path, name: str) -> VaultConfig:
    """The config of the runtime vault `name`: the folder `<base>/<name>`,
    its index in the env-vault default place, always writable, and the
    main vault's server settings for its folders and link format (KTD11).
    What was stored in the app for it comes with the next
    `rebuild_effective_settings`."""
    main = settings.vault_configs()[0]
    root = base / name
    return VaultConfig(
        name=name,
        root=root,
        index_path=root / ".cerebrum" / "index.sqlite3",
        read_only=False,
        daily_note_folder=main.daily_note_folder,
        templates_folder=main.templates_folder,
        link_format=main.link_format,
        home_note="",
        daily_heading=main.daily_heading,
        is_default=False,
        access_without_rule="none",
        history=settings.cerebrum_history,
    )


def live_runtime_vaults(auth_db: AccountsStore) -> dict[str, tuple[int, int]]:
    """The runtime vaults that are not removed, oldest first: `VaultRuntime`'s
    `opened_as` by name."""
    with auth_db.reading() as conn:
        rows = conn.execute(
            "SELECT key, id, times_restored FROM vaults"
            " WHERE source = 'runtime' AND removed_at IS NULL"
            " ORDER BY created_at, key"
        ).fetchall()
    return {row["key"]: (row["id"], row["times_restored"]) for row in rows}


def list_removed(auth_db: AccountsStore) -> list[RemovedVault]:
    with auth_db.reading() as conn:
        rows = conn.execute(
            "SELECT key, removed_at FROM vaults"
            " WHERE source = 'runtime' AND removed_at IS NOT NULL"
            " ORDER BY removed_at DESC, key"
        ).fetchall()
    return [RemovedVault(name=row["key"], removed_at=row["removed_at"]) for row in rows]


def startup_runtime_configs(
    settings: Settings, names: list[str], env_configs: list[VaultConfig]
) -> list[tuple[VaultConfig, str | None]]:
    """The config of every live runtime vault, `names`, with, when its folder fails the
    KTD16 check, the reason: that vault starts `unavailable` and the rest
    of the server starts. Each is checked against the settings' vaults and
    the runtime vaults that passed before it (oldest first), so of two
    vaults on one folder the older keeps it. A blank base folder leaves
    the vaults out, with a warning, since there is nowhere to look."""
    base = settings.cerebrum_vaults_dir
    if base is None:
        if names:
            logger.warning(
                "CEREBRUM_VAULTS_DIR is blank, so the vaults created in the app "
                "(%s) are not served until it is set again",
                ", ".join(names),
            )
        return []
    accepted: list[VaultConfig] = list(env_configs)
    started: list[tuple[VaultConfig, str | None]] = []
    for name in names:
        config, reason = _checked_config(settings, base, name, accepted)
        if reason is None:
            accepted.append(config)
        started.append((config, reason))
    return started


def _checked_config(
    settings: Settings, base: Path, name: str, others: Iterable[VaultConfig]
) -> tuple[VaultConfig, str | None]:
    """The config of a runtime vault that exists, and what is wrong with its folder."""
    config = runtime_config(settings, base, name)
    try:
        check_vault_folder(base, name, footprints(others), settings.auth_db_path)
    except VaultRegistryError as exc:
        logger.error("runtime vault %r is unavailable: %s", name, exc)
        return config, str(exc)
    return config, None


# Starting a vault.


def start_indexing(app: FastAPI, runtime: VaultRuntime) -> None:
    """Build `runtime`'s index in the background, then start its watcher
    and backstop, if this process has the `duties.py`; its history is recorded
    in each. The one path every vault takes -- the settings' vaults
    and restored runtime vaults at startup (KTD9), and a vault created or
    restored while the server runs (KTD13) -- so `stop_all_vault_tasks`
    stops every scan in flight at shutdown."""
    start_history(runtime.config, app.state.database)
    if app.state.duties.mine:
        runtime.index_task = asyncio.create_task(_index_then_watch(app, runtime))


async def _index_then_watch(app: FastAPI, runtime: VaultRuntime) -> None:
    """Build the vault's index off the event loop, then start its watcher
    and backstop (KTD13). A removed vault, or a shutdown, ends it early
    without starting them. A failed build leaves the vault `unavailable`
    and refusing writes -- the main vault included (KTD9) -- unless its
    index was already current and the vault `ready`: it keeps serving that
    index, and its backstop's next rescan tries again."""
    try:
        if not runtime.indexing:
            await run_to_end(runtime.index.check)
        await run_to_end(
            rebuild_index,
            runtime.index,
            runtime.config.root,
            None,
            stop=runtime.rebuild_stop,
        )
    except Exception as exc:  # noqa: BLE001 -- a failed index must not crash the app
        if not runtime.indexing:
            logger.error(
                "vault %r: its index rescan failed (%s); it keeps serving "
                "the index it had, and the next rescan tries again",
                runtime.config.name,
                exc,
            )
            _start_tasks_unless_stopped(app, runtime)
            return
        logger.error(
            "vault %r: could not build its index at %s (%s); it is served "
            "empty and refuses writes until Cerebrum restarts with this fixed",
            runtime.config.name,
            runtime.config.index_path,
            exc,
        )
        runtime.index.retire()
        app.state.retired_indexes.append(runtime.index)
        runtime.index = connect_in_memory()
        runtime.available = False
        runtime.indexing = False
        if not runtime.is_over:
            raise_flag(runtime.failed_flag)
        return
    runtime.indexing = False
    _start_tasks_unless_stopped(app, runtime)


def _start_tasks_unless_stopped(app: FastAPI, runtime: VaultRuntime) -> None:
    """Starts `runtime`'s watcher and backstop, unless it was removed or
    the server is shutting down. No await between the check and starting
    the tasks, so a removal (which sets `removed` before it stops
    anything) can't slip between."""
    if runtime.is_over or runtime.rebuild_stop.is_set():
        return
    # Before the watcher: the vault's notes get their vectors in the
    # background from here on (KTD4). None while search by meaning is off.
    worker = getattr(app.state, "embedding_worker", None)
    if worker is not None:
        worker.register(runtime)
    app.state.word_worker.add(runtime.index)
    # Before the watcher, so that a folder replaced meanwhile is noticed.
    runtime.watched_folder = folder_id(runtime.config.root)
    app.state.start_vault_tasks(runtime)


def _open_runtime(config: VaultConfig, settings: Settings) -> VaultRuntime:
    """A runtime vault over `config`, its index opened. A failure to open
    it gives an `unavailable` vault over an empty in-memory index."""
    pending = PendingRenameCache(
        settings.watcher_rename_pairing_window_seconds, retarget=True
    )
    try:
        index = connect(config.index_path)
    except Exception as exc:  # noqa: BLE001 -- one vault must not fail the request
        _log_not_opened(config, exc)
        return VaultRuntime(
            config=config,
            index=connect_in_memory(),
            pending_renames=pending,
            available=False,
            source="runtime",
        )
    return VaultRuntime(
        config=config,
        index=index,
        pending_renames=pending,
        source="runtime",
        indexing=True,
    )


def _log_not_opened(config: VaultConfig, exc: Exception) -> None:
    logger.error(
        "vault %r: could not open its index at %s (%s)",
        config.name,
        config.index_path,
        exc,
    )


def _publish(app: FastAPI, runtime: VaultRuntime) -> None:
    """Add `runtime` to the registry in one assignment and start indexing it."""
    app.state.vaults = {**app.state.vaults, runtime.config.name: runtime}
    if runtime.available:
        start_indexing(app, runtime)


def _prepare_folder(
    settings: Settings,
    base: Path,
    name: str,
    others: Iterable[VaultConfig],
) -> bool:
    """Check `<base>/<name>` (KTD16) and create it when it is missing.
    Returns whether it already existed, which is what adopting means."""
    folder = check_vault_folder(base, name, footprints(others), settings.auth_db_path)
    if folder.exists() and not folder.is_dir():
        raise VaultRegistryError(f"{folder} exists and is not a folder")
    existed = folder.is_dir()
    if not existed:
        try:
            folder.mkdir(parents=True)
        except OSError as exc:
            raise VaultRegistryError(f"could not create {folder}: {exc}") from exc
    return existed


def _commit_creation(
    app: FastAPI, auth_db: AccountsStore, caller: Caller, runtime: VaultRuntime
) -> None:
    """Record the new vault as a new identity (`vaults` row), so it starts
    with no rules and no policy, and publish it. A main or env vault row of
    the same name -- an env vault taken out of `CEREBRUM_VAULTS` since -- is
    retired first, and with it what was set for it: a name that now means
    this vault must not inherit that. The effective settings are resolved in
    the transaction (a failure rolls the row back), and applied together
    with the vault joining the registry after the commit, under the same
    lock, so it is live with its own preferences and the snapshot is never
    ahead of the database."""
    config = runtime.config
    now = datetime.now(UTC)
    with auth_db.writing() as conn:
        conn.execute(
            "UPDATE vaults SET removed_at = %s WHERE key = %s AND removed_at IS NULL",
            (now, config.name),
        )
        set_history_aside(conn, config.name, str(config.root))
        row = one(
            conn.execute(
                "INSERT INTO vaults"
                " (key, source, created_at, created_by, last_root, last_seen_at)"
                " VALUES"
                " (%s, 'runtime', %s, (SELECT id FROM users WHERE id = %s), %s, %s)"
                " RETURNING id, times_restored",
                (config.name, now, int(caller.user_id), str(config.root), now),
            )
        )
        runtime.opened_as = (row["id"], row["times_restored"])
        snapshot = resolve_effective_settings(app, conn, include=[runtime])
        auth_db.after_commit(lambda: _join(app, runtime, snapshot))


def _join(app: FastAPI, runtime: VaultRuntime, snapshot: EffectiveSettings) -> None:
    apply_effective_settings(app, snapshot, include=[runtime])
    _publish(app, runtime)


def _base_folder(settings: Settings) -> Path:
    if settings.cerebrum_vaults_dir is None:
        raise RuntimeVaultError(409, NO_BASE_FOLDER)
    return settings.cerebrum_vaults_dir


def _configs(app: FastAPI) -> list[VaultConfig]:
    return [runtime.config for runtime in app.state.vaults.values()]


@asynccontextmanager
async def _alone(app: FastAPI) -> AsyncIterator[None]:
    """No other create, remove or restore meanwhile, in any process, and this one
    knows of all before."""
    others = named_lock("the list of vaults")
    # Before `vaults_lock`, which a request may need: another process can take long.
    entering = asyncio.get_running_loop().run_in_executor(
        app.state.follower.waiting, others.__enter__
    )
    try:
        await asyncio.shield(entering)
        async with app.state.vaults_lock:
            await app.state.follower.follow_locked()
            yield
    finally:
        # A thread can't be stopped, and it would keep the lock.
        while not entering.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait([entering])
        if entering.exception() is None:
            others.__exit__(None, None, None)


async def create_vault(
    app: FastAPI, auth_db: AccountsStore, caller: Caller, name: str
) -> tuple[VaultRuntime, bool]:
    """Create the runtime vault `name`, or adopt the folder already there.
    It lists as `indexing` at once. Returns it and whether a folder was
    adopted. Raises `RuntimeVaultError`: 409 for a blank base folder or a
    taken name, 400 for a bad name or folder."""
    settings = get_settings()
    base = _base_folder(settings)
    try:
        validate_vault_name(name)
    except VaultRegistryError as exc:
        raise RuntimeVaultError(400, str(exc)) from exc
    async with _alone(app):
        try:
            check_name_free(name, auth_db, _configs(app))
        except VaultRegistryError as exc:
            raise RuntimeVaultError(409, str(exc)) from exc
        adopted = await _prepare_or_refuse(
            app, settings, base, name, _configs(app), refusal=400
        )
        config = runtime_config(settings, base, name)
        runtime = await app.state.follower.in_thread(
            lambda: _open_runtime(config, settings)
        )
        try:
            _commit_creation(app, auth_db, caller, runtime)
        except Exception:
            runtime.index.close()
            raise
    return runtime, adopted


async def _prepare_or_refuse(  # pylint: disable=too-many-arguments
    app: FastAPI,
    settings: Settings,
    base: Path,
    name: str,
    others: list[VaultConfig],
    *,
    refusal: int,
) -> bool:
    try:
        existed: bool = await app.state.follower.in_thread(
            lambda: _prepare_folder(settings, base, name, others)
        )
        return existed
    except VaultRegistryError as exc:
        raise RuntimeVaultError(refusal, str(exc)) from exc


async def restore_vault(
    app: FastAPI, auth_db: AccountsStore, name: str
) -> tuple[VaultRuntime, bool]:
    """Bring back the removed runtime vault `name`, with its folder (made
    empty when it is gone) and its rules: it is the same `vaults` row again,
    so what was set for it is in effect. Raises `RuntimeVaultError`: 404
    for an unknown name, 409 for a vault that is not removed, a blank base
    folder or a folder that fails the KTD16 check."""
    settings = get_settings()
    base = _base_folder(settings)
    async with _alone(app):
        with auth_db.reading() as conn:
            row = conn.execute(
                "SELECT id, removed_at FROM vaults WHERE source = 'runtime'"
                " AND key = %s ORDER BY id DESC LIMIT 1",
                (name,),
            ).fetchone()
        if row is None:
            raise RuntimeVaultError(404, "Vault not found")
        if row["removed_at"] is None:
            raise RuntimeVaultError(409, f"vault {name!r} is not removed")
        adopted = await _prepare_or_refuse(
            app, settings, base, name, _configs(app), refusal=409
        )
        runtime = await app.state.follower.in_thread(
            lambda: _open_runtime(runtime_config(settings, base, name), settings)
        )
        try:
            with auth_db.writing() as conn:
                restored = one(
                    conn.execute(
                        "UPDATE vaults SET removed_at = NULL,"
                        " times_restored = times_restored + 1 WHERE id = %s"
                        " RETURNING id, times_restored",
                        (row["id"],),
                    )
                )
                runtime.opened_as = (restored["id"], restored["times_restored"])
                snapshot = resolve_effective_settings(app, conn, include=[runtime])
                # As in `_commit_creation`.
                auth_db.after_commit(lambda: _join(app, runtime, snapshot))
        except Exception:
            runtime.index.close()
            raise
    return runtime, adopted


async def remove_vault(app: FastAPI, auth_db: AccountsStore, name: str) -> None:
    """Remove the runtime vault `name`: access ends, the folder and the
    vault's rules stay, and so does the name (restore brings it back).
    Raises `RuntimeVaultError`: 404 for an unknown vault, 400 for the main
    vault or an env vault."""
    async with _alone(app):
        runtime: VaultRuntime | None = app.state.vaults.get(name)
        if runtime is None:
            raise RuntimeVaultError(404, "Vault not found")
        if runtime.source != "runtime":
            raise RuntimeVaultError(
                400, "Only vaults created in the app can be removed"
            )
        with auth_db.writing() as conn:
            conn.execute(
                "UPDATE vaults SET removed_at = %s WHERE source = 'runtime'"
                " AND key = %s AND removed_at IS NULL",
                (datetime.now(UTC), name),
            )
        try:
            await _withdraw(app, runtime)
        finally:
            finishing = app.state.follower.finish(_finish_removal(app, runtime))
        with auth_db.writing() as conn:
            rebuild_effective_settings(app, conn)
    # Not with the lock held, or every request would wait for it.
    await asyncio.shield(finishing)


# Taking a vault out of service, in KTD12's fixed order. The index stays in its
# folder: another process may have it open, and SQLite can crash a process whose file
# is deleted under it.


async def _withdraw(app: FastAPI, runtime: VaultRuntime) -> None:
    """Nobody reaches the vault here from now on. The caller holds the registry lock."""
    _replace(app, runtime, None)
    # Now: one of the same name can come back while the tasks still stop.
    await app.state.follower.in_thread(lambda: detach_history(runtime.config.root))


def _replace(app: FastAPI, runtime: VaultRuntime, by: VaultRuntime | None) -> None:
    if by is None:
        runtime.removed = True
    else:
        runtime.replaced = True
    worker = getattr(app.state, "embedding_worker", None)
    if worker is not None:
        worker.unregister(runtime)
    served = {**app.state.vaults, runtime.config.name: by}
    app.state.vaults = {name: one for name, one in served.items() if one is not None}
    runtime.stop_event.set()
    runtime.rebuild_stop.set()
    lower_flag(runtime.failed_flag)


async def reopen_vaults(app: FastAPI) -> None:
    """Start a vault over whose folder is there again, or whose index was deleted:
    while the folder is missing, an index inside it is kept in memory
    (`connect_in_memory`), each process its own, and nothing is watched. The caller
    holds the registry lock."""
    served = [one for one in app.state.vaults.values() if one.available]
    found = await app.state.follower.in_thread(functools.partial(_reopen, served))
    for runtime, index in found:
        late = dataclasses.replace(
            runtime,
            index=index or connect_in_memory(),
            available=index is not None,
            indexing=index is not None and not index_is_current(index),
            watcher_task=None,
            backstop_task=None,
            index_task=None,
            stop_event=asyncio.Event(),
            rebuild_stop=threading.Event(),
            watched_folder=None,
            reopened_at=time.monotonic(),
        )
        _replace(app, runtime, late)
        app.state.follower.finish(_finish_removal(app, runtime))
        if late.available:
            logger.info("vault %r: opened again", runtime.config.name)
            start_indexing(app, late)


def _reopen(served: list[VaultRuntime]) -> list[tuple[VaultRuntime, IndexFile | None]]:
    """Those to start over, None with one whose index does not open."""
    found: list[tuple[VaultRuntime, IndexFile | None]] = []
    for runtime in served:
        config = runtime.config
        if runtime.index.is_there() and not runtime.has_another_folder:
            continue
        # The wait is for a disk that tells its files apart by numbers that change.
        lately = time.monotonic() - runtime.reopened_at < _REOPEN_SECONDS
        if not config.root.is_dir():
            if runtime.watched_folder is not None:
                # Whatever comes back is another one, though it may look the same.
                runtime.watched_folder = ()
            continue
        if lately:
            continue
        try:
            found.append((runtime, connect(config.index_path)))
        except Exception as exc:  # noqa: BLE001 -- the other vaults go on
            _log_not_opened(config, exc)
            found.append((runtime, None))
    return found


async def _finish_removal(app: FastAPI, runtime: VaultRuntime) -> None:
    await _cancel_tasks([runtime.watcher_task, runtime.backstop_task])
    if runtime.index_task is not None:
        await asyncio.gather(runtime.index_task, return_exceptions=True)
    await asyncio.to_thread(app.state.word_worker.remove, runtime.index)
    runtime.index.retire()
    app.state.retired_indexes.append(runtime.index)


async def follow_vaults(
    app: FastAPI, auth_db: AccountsStore, live: dict[str, tuple[int, int]]
) -> None:
    """Serve the runtime vaults that are `live` in the database, with the settings
    stored there, after another process changed either. The caller holds the registry
    lock."""
    gone = [
        runtime
        for runtime in app.state.vaults.values()
        if runtime.source == "runtime"
        and live.get(runtime.config.name) != runtime.opened_as
    ]
    for runtime in gone:
        # Whatever fails after it, its tasks stop.
        try:
            await _withdraw(app, runtime)
        finally:
            app.state.follower.finish(_finish_removal(app, runtime))
    opened = await app.state.follower.in_thread(
        lambda: _open_and_join(app, auth_db, live)
    )
    for runtime in opened:
        if runtime.available:
            start_indexing(app, runtime)


def _open_and_join(
    app: FastAPI, auth_db: AccountsStore, live: dict[str, tuple[int, int]]
) -> list[VaultRuntime]:
    """Open those that aren't served here yet. They join the registry together with
    the settings."""
    settings = get_settings()
    base = settings.cerebrum_vaults_dir
    opened: list[VaultRuntime] = []

    def join() -> None:
        apply_effective_settings(app, snapshot, include=opened)
        added = {runtime.config.name: runtime for runtime in opened}
        app.state.vaults = {**app.state.vaults, **added}

    try:
        for name, opened_as in live.items():
            if base is None or name in app.state.vaults:
                continue
            others = [*_configs(app), *(runtime.config for runtime in opened)]
            opened.append(_open_live(settings, base, name, others))
            opened[-1].opened_as = opened_as
        with auth_db.writing() as conn:
            snapshot = resolve_effective_settings(app, conn, include=opened)
            # As in `_commit_creation`.
            auth_db.after_commit(join)
    except Exception:
        for runtime in opened:
            runtime.index.close()
        raise
    return opened


def _open_live(
    settings: Settings, base: Path, name: str, others: list[VaultConfig]
) -> VaultRuntime:
    config, reason = _checked_config(settings, base, name, others)
    if reason is None:
        return _open_runtime(config, settings)
    return VaultRuntime(
        config=config,
        index=connect_in_memory(),
        pending_renames=PendingRenameCache(
            settings.watcher_rename_pairing_window_seconds
        ),
        available=False,
        source="runtime",
        reason=reason,
    )


async def _cancel_tasks(tasks: Iterable[asyncio.Task[None] | None]) -> None:
    pending = [task for task in tasks if task is not None]
    for task in pending:
        task.cancel()
    results = await asyncio.gather(*pending, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException) and not isinstance(
            result, asyncio.CancelledError
        ):
            logger.warning(
                "watcher/backstop task did not shut down cleanly: %s", result
            )


# Shutdown.


async def stop_all_vault_tasks(app: FastAPI) -> None:
    """Stop the indexing, watcher and backstop of every vault in the
    registry: an index build first, so it can't start a watcher after the
    watchers were stopped."""
    runtimes: list[VaultRuntime] = list(app.state.vaults.values())
    for runtime in runtimes:
        runtime.rebuild_stop.set()
        runtime.stop_event.set()
    indexing = [r.index_task for r in runtimes if r.index_task is not None]
    await asyncio.gather(*indexing, return_exceptions=True)
    await _cancel_tasks(
        task for r in runtimes for task in (r.watcher_task, r.backstop_task)
    )


async def stop_embedding_worker(app: FastAPI) -> None:
    """Wait for the embedding worker's current batch and stop its thread.
    After the scans have stopped (they register vaults with it) and before
    the index connections close."""
    worker = getattr(app.state, "embedding_worker", None)
    if worker is not None:
        await asyncio.to_thread(worker.stop)


async def stop_word_worker(app: FastAPI) -> None:
    """As `stop_embedding_worker`, for the thread behind the word indexes."""
    await asyncio.to_thread(app.state.word_worker.stop)


def close_vault_indexes(app: FastAPI) -> None:
    """Close the index of every vault, the removed ones and ones
    that replaced a failed index included. Runs after every task stopped."""
    for runtime in app.state.vaults.values():
        runtime.index.close()
    for index in app.state.retired_indexes:
        index.close()
