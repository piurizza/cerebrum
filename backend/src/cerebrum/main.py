from __future__ import annotations

import asyncio
import functools
import logging
import os
import sqlite3
import sys
import threading
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastmcp.server.http import StarletteWithLifespan
from starlette.middleware import Middleware

from cerebrum import __version__
from cerebrum.accounts.vault_identity import reconcile_vaults
from cerebrum.accounts.vault_policy import warn_if_variable_shadows_main_default
from cerebrum.accounts.vault_rules import backfill_agent_rules
from cerebrum.activity import run_activity_prune
from cerebrum.api import health
from cerebrum.api.auth import unauthenticated_router
from cerebrum.api.errors import add_error_answers
from cerebrum.api.oidc import oidc_router
from cerebrum.api.paging import NEXT_CURSOR_HEADER
from cerebrum.api.router import api_router
from cerebrum.api.search import CORRECTED_HEADER, MEANING_SKIPPED_HEADER, MODE_HEADER
from cerebrum.api.status import metrics_router
from cerebrum.auth_db import AccountsStore
from cerebrum.background import run_to_end
from cerebrum.database.copy_accounts import copy_accounts, is_copy_of
from cerebrum.database.migrate import migrate
from cerebrum.database.pool import DatabaseError, Pool, open_pool
from cerebrum.duties import Duties, run_outage_watch
from cerebrum.following import Follower
from cerebrum.history.worker import run_history, start_history, stop_history
from cerebrum.index.db import connect, connect_in_memory
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import PendingRenameCache, rebuild_index
from cerebrum.index.version import index_is_current
from cerebrum.index.watcher import watch_vault
from cerebrum.index.word_worker import WordWorker
from cerebrum.mcp.auth import DiscoverabilityHintMiddleware
from cerebrum.mcp.direct import DirectCalls
from cerebrum.mcp.server import create_mcp_server
from cerebrum.notes import file_lock
from cerebrum.notes.service import vault_folder_ids
from cerebrum.request_log import RememberClient, log_clients
from cerebrum.runtime_vaults import (
    close_vault_indexes,
    live_runtime_vaults,
    start_indexing,
    startup_runtime_configs,
    stop_all_vault_tasks,
    stop_embedding_worker,
    stop_word_worker,
)
from cerebrum.search.worker import start_embedding_worker
from cerebrum.settings import Settings, VaultConfig, get_settings
from cerebrum.settings_store import clear_settings, rebuild_effective_settings
from cerebrum.trash_purge import run_trash_purge
from cerebrum.vault_registry import (
    check_vaults_dir_at_startup,
    refuse_names_of_runtime_vaults,
)
from cerebrum.vaults import VaultRuntime, VaultSource

logger = logging.getLogger(__name__)

# How long a busy thread keeps the others waiting, 5 ms unless set. A save runs some
# twenty statements and queues again after each, so under heavy load it took a
# third of a second.
THREAD_TURN_SECONDS = 0.0005


async def _run_backstop_rescan(
    index: IndexFile,
    vault_root: Path,
    settings: Settings,
    pending_renames: PendingRenameCache | None = None,
    stop: threading.Event | None = None,
) -> None:
    """Periodically rebuild the index from scratch as a self-healing
    backstop for changes the live watcher missed (a debounce edge case, a
    watcher restart gap, or `watch_vault` itself having given up after an
    unrecoverable `awatch()` error -- R4).

    Mirrors `watch_vault`'s loop-level try/except shape (see watcher.py),
    but per-iteration rather than around the whole loop: one bad
    `rebuild_index` call (a transiently locked file, an unexpected
    exception) must not permanently kill this safety net for the rest of
    the process's life (KTD9), so each tick is caught and logged on its
    own rather than letting the loop -- and this task -- die outright.

    `pending_renames` should be the SAME instance passed to `watch_vault`
    (see `lifespan` below) -- sharing it is what lets a cross-window
    rename survive a backstop tick landing between its two watcher
    batches (R9), rather than the tick indexing the new path first and
    permanently defeating pairing for that rename.

    `stop`, once set, ends a rescan in progress early, so a shutdown that
    waits for it doesn't wait for a whole scan of a large vault.
    """
    while True:
        try:
            await asyncio.sleep(settings.watcher_backstop_interval_seconds)
            await run_to_end(
                rebuild_index, index, vault_root, pending_renames, stop=stop
            )
        # `asyncio.CancelledError` is a `BaseException`, not an `Exception`
        # (Python 3.8+) -- this deliberately does *not* catch it, so
        # `task.cancel()` (shutdown, KTD9) still interrupts this loop
        # normally rather than being swallowed as just another bad tick.
        except Exception as exc:  # noqa: BLE001 -- one bad tick must not kill the loop
            logger.warning("backstop rescan iteration failed: %s", exc)


def _is_there(path: Path) -> bool:
    """`path.exists()`, but stopping startup when nobody can tell: from Python
    3.14 on, `exists()` says False for a file in a folder it may not read."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise RuntimeError(
            f"Can't check whether the accounts database {path} exists: "
            f"{exc.strerror}. Let Cerebrum's user read its folder, then start again."
        ) from exc
    return True


def _take_over_old_accounts(settings: Settings, auth_db: AccountsStore) -> None:
    """Copy the accounts of 0.10 into a database that has none. Never start
    without them: it would look as if they were lost, and make AUTH_SETUP_TOKEN
    usable again by anyone who has it."""
    in_vault = settings.cerebrum_vault_path / ".cerebrum" / "auth.sqlite3"
    old = settings.cerebrum_auth_db_path or in_vault
    has_accounts = _has_accounts(auth_db)
    if not _is_there(old):
        if has_accounts:
            return
        if old == in_vault or not _is_there(in_vault):
            logger.info("no accounts yet, and none of an older version in %s", old)
            return
        raise RuntimeError(
            f"CEREBRUM_AUTH_DB_PATH names {old}, which isn't there, and the vault has"
            f" the accounts of an older Cerebrum in {in_vault}. If they are this"
            " server's, remove CEREBRUM_AUTH_DB_PATH and start again: they are copied"
            f" to the database. If they are another server's, make {old} an empty"
            " file."
        )
    # Empty: those in the vault are another server's.
    if old.stat().st_size == 0:
        return
    note = old.with_name(f"{old.name}.copied")
    if has_accounts:
        _check_copied_accounts(old, note, auth_db)
        return
    if _is_there(note):
        if _has_accounts(auth_db):
            # Another process that is starting copied them just now.
            return
        raise RuntimeError(
            f"The accounts in {old} were already copied to a database, and the one in"
            " use has none. If that database was lost, restore a backup of it. To"
            f" copy the old accounts again, as they were then, delete {note}. To start"
            f" without any, move {old} away and make an empty file there."
        )
    if copy_accounts(old, auth_db):
        _note_the_copy(note)


def _has_accounts(auth_db: AccountsStore) -> bool:
    with auth_db.reading() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def _note_the_copy(note: Path) -> None:
    try:
        note.write_text(f"{datetime.now(UTC).isoformat()}\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("could not note in %s that it was copied: %s", note, exc)


def _check_copied_accounts(old: Path, note: Path, auth_db: AccountsStore) -> None:
    """Never stops the start: the file is no longer needed."""
    try:
        if not note.exists():
            # The server was stopped between the two.
            if is_copy_of(old, auth_db):
                _note_the_copy(note)
            return
        files = (old, old.with_name(f"{old.name}-wal"))
        used = max(file.stat().st_mtime for file in files if file.exists())
        if used > note.stat().st_mtime:
            logger.warning(
                "%s was used after its accounts were copied, as by going back to an"
                " older version. What changed there, such as a revoked token, is not"
                " in the database.",
                old,
            )
    except (OSError, sqlite3.Error) as exc:
        logger.info("could not look at the old accounts in %s: %s", old, exc)


def _check_settings_at_startup(app: FastAPI, settings: Settings) -> None:
    """Refuse the settings that would start the server on the wrong state,
    and record whether `CEREBRUM_VAULTS_DIR` is missing its mount."""
    app.state.vaults_dir_not_mounted = check_vaults_dir_at_startup(settings)


def _prepare_vault_folder(config: VaultConfig) -> bool:
    """Create the main vault's folder when it is writable, as a
    single-vault install always has. Any other missing folder is never
    created: a read-only vault's is someone else's, and an extra vault's
    is usually a bind mount that isn't there, so creating it would hide
    notes inside the container. The app still starts, with nothing to
    show for that vault, writes to it refused, and a warning naming it.
    Returns whether the folder exists."""
    if config.is_default and not config.read_only:
        config.root.mkdir(parents=True, exist_ok=True)
    if config.root.is_dir():
        return True
    logger.warning(
        "vault %r at %s does not exist; it serves nothing and refuses "
        "writes until it appears",
        config.name,
        config.root,
    )
    return False


def _open_index(config: VaultConfig, folder_exists: bool) -> IndexFile:
    """The vault's index. When the folder is missing and the
    index file would live inside it, the index is kept in memory instead,
    since opening the file would create the folder."""
    if not folder_exists and config.index_path.resolve().is_relative_to(
        config.root.resolve()
    ):
        return connect_in_memory()
    return connect(config.index_path)


def _unavailable_index(config: VaultConfig, step: str, exc: Exception) -> IndexFile:
    """An empty in-memory index for an extra vault whose own index failed
    to `step` at startup -- an unwritable folder, a corrupt file. One
    extra vault must not take the server and the other vaults down with
    it, so it is served unavailable instead: empty, `ok: false`, refusing
    writes, without a watcher (`VaultRuntime`). The main vault failing to
    open its index still stops startup; any vault whose background build
    fails is handled the same way by `runtime_vaults._index_then_watch`."""
    logger.error(
        "vault %r: could not %s its index at %s (%s); it is served empty and "
        "refuses writes until Cerebrum restarts with this fixed",
        config.name,
        step,
        config.index_path,
        exc,
    )
    return connect_in_memory()


def _host_folder_ids(
    vaults: dict[str, VaultRuntime],
) -> dict[str, set[tuple[int, int]]]:
    """Per vault, the `(st_dev, st_ino)` of every folder its scan would
    enter, for `_refuse_vaults_nested_on_the_host`. The scans run in the
    background once the API answers (KTD9), so this walks the folders
    only, with the scan's rules (`vault_folder_ids`), without reading a
    note. A vault served unavailable is walked too: its folder is still on
    disk, so another vault inside it would still show its notes twice. A
    missing folder can't nest. A vault whose folder failed the KTD16 check
    is not walked: its folder is not its own, and the vault it overlaps is
    walked itself."""
    return {
        name: (
            vault_folder_ids(runtime.config.root)
            if runtime.reason is None and runtime.config.root.is_dir()
            else set()
        )
        for name, runtime in vaults.items()
    }


def _mark_unavailable(runtime: VaultRuntime, reason: str) -> None:
    """Serve a runtime vault empty, without a watcher, from now on: its
    folder turned out to be inside another vault on the host."""
    if runtime.reason is None:
        runtime.reason = reason
    runtime.available = False
    runtime.index.close()
    runtime.index = connect_in_memory()


def _refuse_vaults_nested_on_the_host(
    vaults: dict[str, VaultRuntime], walked: dict[str, set[tuple[int, int]]]
) -> None:
    """Stop startup when one vault's folder is another vault's folder, or
    a folder inside it, on disk. The settings already refuse paths that
    nest; this catches what paths can't show, such as Docker bind mounts
    of `~/notes` and `~/notes/work` at unrelated container paths. `walked`
    holds, per vault, the `(st_dev, st_ino)` of every folder its scan
    would enter (`_host_folder_ids`). A missing folder can't nest.

    A vault created in the app is never the reason to stop (KTD16): of the
    two, it is marked `unavailable` with the reason instead, so one bad
    folder can't block a restart."""
    for name, runtime in vaults.items():
        try:
            stat = os.stat(runtime.config.root)
        except OSError:
            continue
        for other, folder_ids in walked.items():
            if other == name or (stat.st_dev, stat.st_ino) not in folder_ids:
                continue
            message = (
                f"vault {name!r} ({runtime.config.root}) is the same folder "
                f"as vault {other!r} ({vaults[other].config.root}), or a "
                "folder inside it, on the host: mount each vault from a "
                "host folder of its own, none inside another"
            )
            culprit = next(
                (r for r in (runtime, vaults[other]) if r.source == "runtime"), None
            )
            if culprit is None:
                raise RuntimeError(message)
            logger.error(
                "runtime vault %r is unavailable: %s", culprit.config.name, message
            )
            _mark_unavailable(culprit, message)
            walked[culprit.config.name] = set()
            if culprit is runtime:
                break


async def _watch(runtime: VaultRuntime, settings: Settings) -> None:
    file_lock.raise_flag(runtime.watched_flag)
    try:
        await watch_vault(
            runtime.index,
            runtime.config.root,
            settings,
            runtime.stop_event,
            runtime.pending_renames,
        )
        runtime.awaits_folder = not runtime.config.root.is_dir()
    finally:
        file_lock.lower_flag(runtime.watched_flag)


def _start_background_tasks(runtime: VaultRuntime, settings: Settings) -> None:
    """Start one vault's watcher and backstop rescan. Both get the
    vault's own `pending_renames` (R9), so a rename whose delete and
    create land in separate watcher debounce batches also survives a
    backstop tick landing between them -- passing each task its own
    instance would let the backstop index the new path first and
    permanently defeat pairing for that rename, since an already-indexed
    path is never a rename target."""
    root = runtime.config.root
    try:
        # No live watcher on a missing folder: `awatch()` would only fail
        # and stop. `reopen_vaults` starts over once the folder appears.
        runtime.awaits_folder = not root.is_dir()
        if not runtime.awaits_folder:
            runtime.watcher_task = asyncio.create_task(_watch(runtime, settings))
        runtime.backstop_task = asyncio.create_task(
            _run_backstop_rescan(
                runtime.index,
                root,
                settings,
                runtime.pending_renames,
                runtime.rebuild_stop,
            )
        )
    except Exception as exc:  # noqa: BLE001 -- see comment below
        # Defensive backstop only -- task creation raising synchronously
        # is not the primary protection R4 asks for. A missing/unreadable
        # vault path surfaces asynchronously instead, on watch_vault's
        # first awatch() iteration inside its own task, which watch_vault
        # already catches internally (see watcher.py).
        logger.warning(
            "failed to start watcher/backstop tasks for vault %r: %s",
            runtime.config.name,
            exc,
        )


def _build_runtime(
    config: VaultConfig,
    settings: Settings,
    stack: AsyncExitStack,
    *,
    source: VaultSource,
    reason: str | None = None,
) -> VaultRuntime:
    """One vault's runtime with its index opened, closed again when `stack`
    unwinds. `reason` is why a runtime vault's folder failed the KTD16
    check: it starts `unavailable` over an empty in-memory index, and its
    folder is left alone. An extra vault whose index can't open does the
    same; the main vault's failure stops startup."""
    available = reason is None
    if reason is not None:
        index = connect_in_memory()
    else:
        folder_exists = _prepare_vault_folder(config)
        try:
            index = _open_index(config, folder_exists)
        except Exception as exc:
            if config.is_default:
                raise
            index = _unavailable_index(config, "open", exc)
            available = False
    stack.callback(index.close)
    # `retarget=False` keeps a read-only vault's renames from rewriting the
    # notes that link to them (see PendingRenameCache).
    return VaultRuntime(
        config=config,
        index=index,
        pending_renames=PendingRenameCache(
            settings.watcher_rename_pairing_window_seconds,
            retarget=not config.read_only,
        ),
        available=available,
        source=source,
        reason=reason,
    )


def _build_vaults(
    settings: Settings,
    auth_db: AccountsStore,
    configs: list[VaultConfig],
    stack: AsyncExitStack,
) -> dict[str, VaultRuntime]:
    """The vaults of the settings, `configs`, then those created in the app."""
    vaults = {
        config.name: _build_runtime(config, settings, stack, source="env")
        for config in configs
    }
    live = live_runtime_vaults(auth_db)
    for config, reason in startup_runtime_configs(settings, list(live), configs):
        runtime = _build_runtime(
            config, settings, stack, source="runtime", reason=reason
        )
        runtime.opened_as = live[config.name]
        vaults[config.name] = runtime
    return vaults


def _start_duties(app: FastAPI) -> None:
    """What `Duties` begins. Each vault's watcher and backstop start when its scan
    ends: they assume the index already reflects an initial full scan. A vault whose
    index is current (`index_is_current`) is `ready` at once and rescans behind, stale
    reads meanwhile being acceptable; any other is `indexing` until its scan ends, so
    the search tools ask for a retry (KTD9). An unavailable vault gets none of it and
    stays empty until a restart."""
    app.state.embedding_worker = start_embedding_worker()
    app.state.word_worker.start()
    for runtime in app.state.vaults.values():
        if runtime.available:
            start_indexing(app, runtime)
        else:
            file_lock.raise_flag(runtime.failed_flag)
    # Independent of the watcher: the log can be on with it off. Each pass reads the
    # retention in force then, so one set in the app applies without a restart, and
    # entries are pruned while the log is off.
    app.state.activity_prune_task = asyncio.create_task(run_activity_prune(app))
    app.state.trash_purge_task = asyncio.create_task(run_trash_purge(app))
    app.state.clearing_up = [app.state.activity_prune_task, app.state.trash_purge_task]


async def _stop_clearing_up(app: FastAPI) -> None:
    for task in app.state.clearing_up:
        await _stop_task(task)


def _open_database(settings: Settings, stack: AsyncExitStack) -> Pool:
    """The PostgreSQL database with its tables up to date."""
    url = settings.cerebrum_database_url
    if url is None or not url.get_secret_value().strip():
        raise DatabaseError(
            "Cerebrum needs a PostgreSQL database (16 or newer). Set"
            " CEREBRUM_DATABASE_URL to its address, such as"
            " postgresql://user:password@host:5432/cerebrum."
        )
    pool = open_pool(
        url.get_secret_value().strip(), processes=settings.cerebrum_processes or 4
    )
    stack.callback(pool.close)
    migrate(pool)
    return pool


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    _check_settings_at_startup(app, settings)
    sys.setswitchinterval(THREAD_TURN_SECONDS)
    async with AsyncExitStack() as stack:
        # Before anything changes a note.
        file_lock.share(settings.auth_db_path.with_name("notes.lock"))
        stack.callback(file_lock.unshare)
        app.state.database = _open_database(settings, stack)
        # Before the vaults: the runtime vaults are recorded in it (KTD12).
        app.state.auth_db = AccountsStore(app.state.database)
        _take_over_old_accounts(settings, app.state.auth_db)
        configs = settings.vault_configs()
        refuse_names_of_runtime_vaults(app.state.auth_db, configs)
        # Each configured vault's identity, before anything reads a rule or
        # a runtime vault is loaded.
        reconcile_vaults(app.state.auth_db, configs)
        # Before the first read of what it follows.
        app.state.follower = Follower(app, app.state.auth_db)
        # A variable wider than a saved default widens access on upgrade.
        warn_if_variable_shadows_main_default(app.state.auth_db, configs[0])

        # One runtime per served vault (KTD3), each with its own index:
        # the settings' vaults, then the runtime vaults.
        vaults = _build_vaults(settings, app.state.auth_db, configs, stack)
        # A vault's default access applies to people only; an agent that
        # reached a vault through one gets the same level as a rule (once).
        backfill_agent_rules(
            app.state.auth_db, [runtime.config for runtime in vaults.values()]
        )
        app.state.vaults = vaults
        # What admins changed in the app, laid over the environment: every
        # vault's config follows it from here on, and it is rebuilt at each
        # change (`settings_store.py`). Cleared at shutdown.
        with app.state.auth_db.writing() as conn:
            rebuild_effective_settings(app, conn)
        stack.callback(clear_settings, app)
        # `vault_configs()` lists the main vault first.
        app.state.default_vault = configs[0].name
        # The registry is replaced, never mutated, under this lock
        # (`runtime_vaults.py`); a removed vault's index waits in
        # `retired_indexes` for shutdown, which closes every index after
        # the tasks have stopped.
        app.state.vaults_lock = asyncio.Lock()
        app.state.retired_indexes = []
        app.state.start_vault_tasks = functools.partial(
            _start_background_tasks, settings=settings
        )
        stack.callback(close_vault_indexes, app)
        stack.callback(stop_history, app)

        # FastMCP's ASGI sub-app has its own lifespan (managing its internal
        # task group/session manager) that is never invoked just by being
        # Mount()-ed -- it must be explicitly entered here, through the same
        # AsyncExitStack as the db connections, so both tear down cleanly (in
        # LIFO order) if startup fails partway through (KTD3). Read off
        # `app.state` rather than a closure: `create_mcp_server(app)` (KTD8)
        # needs `app` to already exist, which happens after `FastAPI(...)`
        # is constructed with this `lifespan` reference, so the mount can't
        # be captured by this function's closure at definition time.
        #
        # Entered before the host-nesting check (not after) so that its
        # refusal -- this lifespan's only other failure-prone step --
        # exercises the AsyncExitStack's unwind through an *already-entered*
        # MCP session manager, not just the db connections; the two steps
        # don't depend on each other, so this ordering is free.
        mcp_app: StarletteWithLifespan | None = getattr(app.state, "mcp_app", None)
        if mcp_app is not None:
            await stack.enter_async_context(mcp_app.lifespan(mcp_app))

        # Before any scan, and before the API answers: a folder walk is
        # enough to see two vaults that are one folder on the host.
        _refuse_vaults_nested_on_the_host(vaults, _host_folder_ids(vaults))

        if not settings.watcher_enabled:
            app.state.start_vault_tasks = _no_background_tasks
        # None when no embeddings endpoint is configured (KTD4), or another process
        # has the duties. Vaults register with it when their scan ends. Stopped
        # after the scans (which register) and before the connections close.
        app.state.embedding_worker = None
        stack.push_async_callback(stop_embedding_worker, app)
        app.state.word_worker = WordWorker()
        stack.push_async_callback(stop_word_worker, app)
        # Registered before any scan starts, and after MCP, so on shutdown
        # every scan in flight stops first, then the watchers and backstops
        # -- before the index and accounts connections close (KTD2). Covers
        # the vaults created while running too.
        stack.push_async_callback(stop_all_vault_tasks, app)
        stack.push_async_callback(app.state.follower.stop)
        app.state.clearing_up = []
        stack.push_async_callback(_stop_clearing_up, app)
        app.state.duties = Duties(app, functools.partial(_start_duties, app))
        for runtime in vaults.values():
            if runtime.available:
                runtime.indexing = not index_is_current(runtime.index)
                start_history(runtime.config, app.state.database)
        app.state.duties.take()
        for run in (
            app.state.follower.run(),
            run_history(app),
            app.state.duties.run(),
            run_outage_watch(app),
        ):
            stack.push_async_callback(_stop_task, asyncio.create_task(run))

        yield


def _no_background_tasks(_runtime: VaultRuntime) -> None:
    """What `app.state.start_vault_tasks` is while the watcher is off."""


async def _stop_task(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _configure_logging(level: str) -> None:
    """Send Cerebrum's own log lines to stderr at `level` (LOG_LEVEL).
    Without this they went to Python's default, which drops anything below
    a warning, so info lines -- several about sign-in problems -- never
    showed. Idempotent: `create_app` can run more than once per process."""
    package_logger = logging.getLogger("cerebrum")
    package_logger.setLevel(level)
    if not package_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(levelname)s:     %(name)s: %(message)s")
        )
        package_logger.addHandler(handler)


def create_app() -> FastAPI:
    settings = get_settings()
    _configure_logging(settings.log_level)
    log_clients()

    app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Without this a page on another origin can't read the headers.
        expose_headers=[
            NEXT_CURSOR_HEADER,
            MODE_HEADER,
            MEANING_SKIPPED_HEADER,
            CORRECTED_HEADER,
        ],
    )
    app.add_middleware(RememberClient)
    app.include_router(api_router, prefix="/api")
    add_error_answers(app)
    # Mounted directly on `app`, not through `api_router` (see api/auth.py):
    # this router carries routes -- register, login, refresh -- that must
    # work with no `Authorization` header, so it must never end up behind
    # `api_router`'s default auth dependency.
    app.include_router(unauthenticated_router, prefix="/api/auth")
    # Same reasoning for the OpenID Connect start and callback routes (see
    # api/oidc.py): whoever calls them is not signed in yet. Always
    # mounted; they answer 404 when no provider is configured.
    app.include_router(oidc_router, prefix="/api/auth/oidc")
    # Also mounted directly on `app`, not through `api_router` (see
    # router.py): the Docker healthcheck hits this with no `Authorization`
    # header, so it must never end up behind `api_router`'s default auth
    # dependency either.
    app.include_router(health.router, prefix="/api")
    app.include_router(metrics_router)

    if settings.mcp_enabled:
        mcp = create_mcp_server(app)
        mcp_app = mcp.http_app(
            path="/",
            # No sessions: nothing here is ever sent to a client unasked, and an
            # assistant goes on after a restart without connecting again. One
            # JSON answer a call, as there is nothing to stream.
            stateless_http=True,
            json_response=True,
            middleware=[Middleware(DirectCalls, server=mcp)],
        )
        # `app.state.mcp_app` keeps pointing at the *unwrapped* app: the
        # lifespan above needs its real `.lifespan` attribute
        # (`StarletteWithLifespan`-specific), which a plain ASGI-callable
        # wrapper wouldn't carry.
        app.state.mcp_app = mcp_app
        # Own prefix (KTD2): `router.py`'s notes-catch-all route-ordering
        # hazard only applies within `api_router`'s own registration order --
        # a separate `Mount()` at a disjoint prefix sidesteps that class of
        # collision entirely rather than adding a new instance of it.
        # Wrapped in `DiscoverabilityHintMiddleware` (R9): FastMCP's own
        # `RequireAuthMiddleware` gives `verify_token()` no channel to
        # attach a message to its 401 responses, so the rewrite happens
        # one layer up, in front of the mount, instead.
        app.mount("/api/mcp", DiscoverabilityHintMiddleware(mcp_app))
        # Asked first: each call of an agent would otherwise be compared with
        # every route of the REST API before it gets here.
        app.router.routes.insert(0, app.router.routes.pop())

    return app


app = create_app()


def run() -> None:
    # 127.0.0.1, not 0.0.0.0: the latter is a bind-all address, not a
    # connectable one, so the "Running on http://0.0.0.0:8000" link
    # uvicorn prints isn't clickable. Docker's CMD binds 0.0.0.0 explicitly
    # since it needs to accept connections from outside the container.
    uvicorn.run("cerebrum.main:app", host="127.0.0.1", port=8000, reload=True)
