from __future__ import annotations

import asyncio
import dataclasses
import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from starlette.datastructures import State

from cerebrum.accounts.vault_access import (
    VaultRole,
    at_least,
    rule_key,
    vault_role,
)
from cerebrum.accounts.vault_identity import vault_id_for_key
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import PendingRenameCache
from cerebrum.index.version import index_is_current
from cerebrum.notes.file_lock import is_flagged
from cerebrum.read_only import (
    VaultFolderMissingError,
    VaultReadOnlyError,
    WriteAccessRequiredError,
)
from cerebrum.settings import AccessRole, VaultConfig

# The lowest level a route or tool needs: `read` for a read, `propose` for
# a create, edit or delete (which a propose account is routed on, R6),
# `write` for what only a direct write can do.
AccessNeeded = Literal["read", "propose", "write"]
VaultStatus = Literal["ready", "indexing", "unavailable"]
VaultSource = Literal["env", "runtime"]


def folder_id(folder: Path) -> tuple[int, ...]:
    """Tells a folder from one made later in its place. Empty without one."""
    try:
        about = folder.stat()
        # A new folder can get the number of one just deleted. Python before 3.15
        # and other systems don't tell when it was made.
        made = 0
        if hasattr(os, "statx"):
            flag: int = os.STATX_BTIME  # type: ignore[attr-defined]
            made = os.statx(folder, flag).stx_btime_ns or 0
    except OSError:
        return ()
    return about.st_dev, about.st_ino, made


@dataclass
class VaultRuntime:  # pylint: disable=too-many-instance-attributes
    """One served vault while the app runs: its settings, its own index,
    and the watcher and backstop that keep that index current.
    The lifespan builds one per `Settings.vault_configs()` entry and keeps
    them in `app.state.vaults`, keyed by name."""

    config: VaultConfig
    index: IndexFile
    # Shared by this vault's watcher and backstop (R9); never by two
    # vaults, so a rename can only pair within one vault.
    pending_renames: PendingRenameCache
    # None when the watcher is turned off or failed to start.
    watcher_task: asyncio.Task[None] | None = None
    backstop_task: asyncio.Task[None] | None = None
    # False for an extra vault whose index could not be opened at startup
    # (`main.py`), or any vault whose index build failed
    # (`runtime_vaults.py`): it is served empty from an in-memory index,
    # with no watcher, and refuses writes like a vault whose folder is
    # missing.
    available: bool = True
    # Where the vault comes from: the settings (`env`, the main vault
    # included) or an admin creating it in the app (`runtime`, KTD11).
    source: VaultSource = "env"
    # The `vaults` row of a runtime vault and how often it was restored: another
    # process that removed and restored it changed this (`following.py`).
    opened_as: tuple[int, int] | None = None
    # Why a runtime vault was marked unavailable at startup (its folder
    # failed the KTD16 check, or sits inside another vault on the host).
    reason: str | None = None
    # True while a vault's index is not yet built: from a vault's creation,
    # or from startup for an index that is new or needs a backfill, until
    # that build ends (KTD9, KTD13). A vault whose index is current starts
    # False while its startup rescan still runs (`index_task`).
    indexing: bool = False
    # Set the moment an admin removes a runtime vault (KTD12), before it is
    # taken out of the registry: a lookup that still holds the old registry
    # treats the vault as unknown.
    removed: bool = False
    # Set when the vault was opened anew (`reopen_vaults`) and another runtime has
    # its place. Whoever still holds this one must not take the vault for removed.
    replaced: bool = False
    # Each runtime owns what stops it, so one vault can stop alone
    # (KTD12): the watcher's stop event, and the flag `rebuild_index`
    # checks between notes (a thread reads it, so it is not an asyncio
    # event).
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    rebuild_stop: threading.Event = field(default_factory=threading.Event)
    index_task: asyncio.Task[None] | None = None
    # The folder (`folder_id`) when its watcher was due; None in a process that
    # doesn't watch it.
    watched_folder: tuple[int, ...] | None = None
    # When `reopen_vaults` last started it over, by `time.monotonic()`.
    reopened_at: float = -math.inf

    @property
    def is_over(self) -> bool:
        """Whether nothing is to be done for this runtime any more."""
        return self.removed or self.replaced

    @property
    def has_another_folder(self) -> bool:
        """Whether the folder came, or was replaced, after its watcher was due. A
        watcher stays with the folder it began with."""
        return self.watched_folder not in (None, folder_id(self.config.root))

    @property
    def ok(self) -> bool:
        """Whether the vault can be served right now: it started, and its
        folder is a folder. False is what `GET /api/vaults` reports as
        `ok: false` and the health check as `degraded`."""
        return self.has_index and self.config.root.is_dir()

    @property
    def has_index(self) -> bool:
        """False when it could not be opened or built, here or by the process
        that builds it."""
        return self.available and not (
            self._is_built_elsewhere and is_flagged(self.failed_flag)
        )

    @property
    def _is_built_elsewhere(self) -> bool:
        """Whether another process builds the index (`duties.py`)."""
        return self.indexing and self.index_task is None

    @property
    def failed_flag(self) -> str:
        """Raised (`notes/file_lock.py`) by the process that couldn't build the
        index."""
        return f"no index for {self.config.root}"

    @property
    def watched_flag(self) -> str:
        """Raised by the process that watches the folder, while it does."""
        return f"watching {self.config.root}"

    @property
    def status(self) -> VaultStatus:
        """`unavailable` when the vault is not `ok`, `indexing` while its
        first index build runs, else `ready`."""
        if not self.ok:
            return "unavailable"
        if self._is_built_elsewhere and index_is_current(self.index):
            self.indexing = False
        return "indexing" if self.indexing else "ready"

    @property
    def unavailable_reason(self) -> str | None:
        """What is wrong with a vault that is not `ok`, for an admin: the
        text names a server path, so members never get it."""
        if self.ok:
            return None
        if self.reason is not None:
            return self.reason
        if not self.has_index or self.config.root.is_dir():
            return (
                "its index could not be opened or built; see the server log, "
                "and restart Cerebrum once that is fixed"
            )
        return f"its folder {self.config.root} is missing or not a folder"


@dataclass(frozen=True)
class VaultAccess:
    """The vault a request or tool call addresses, and what the caller
    may do there."""

    runtime: VaultRuntime
    role: VaultRole


# What a REST client is told when a write meets an extra vault whose
# index failed to open or build at startup (`main.py`).
VAULT_FAILED_TO_START = (
    "This vault failed to start (its index could not be opened or built); "
    "see the server log. Nothing was written."
)


class VaultFailedToStartError(Exception):
    """A write was attempted on an extra vault whose folder is there but
    whose index could not be opened or built at startup: unlike a missing
    folder, nothing the user does to the folder fixes it -- the server log
    says what failed, and a restart with that fixed does."""

    def __init__(self, message: str = VAULT_FAILED_TO_START) -> None:
        super().__init__(message)


class VaultNotFoundError(LookupError):
    """No vault is named `name`, or the caller may not use it. One error
    for both, so an account learns no names of vaults it can't use."""

    def __init__(self, name: str) -> None:
        super().__init__(f"No vault named {name!r}")
        self.name = name


def caller_role(
    auth_db: AccountsStore, caller: Caller, runtime: VaultRuntime
) -> VaultRole | None:
    """What `caller` may do in `runtime`'s vault: the account's role
    (`vault_role`, the one access rule), capped at `read` for a read-only
    token (KTD3). `None` when the account may not use the vault at all, or the
    token is for others."""
    if caller.vaults is not None:
        with auth_db.reading() as conn:
            vault_id = vault_id_for_key(conn, rule_key(runtime.config))
        if vault_id not in caller.vaults:
            return None
    role = vault_role(auth_db, caller.user_id, runtime.config)
    if role is not None and caller.read_only:
        return "read"
    return role


def management_role(
    auth_db: AccountsStore, user_id: str, runtime: VaultRuntime
) -> AccessRole | None:
    """`user_id`'s level in `runtime`'s vault as a person who manages its
    access. A vault served read-only limits what is done to its notes, not
    who may manage its access, so that cap is left out (and a read-only
    token's, which is the caller's to apply)."""
    config = dataclasses.replace(runtime.config, read_only=False)
    return vault_role(auth_db, user_id, config, to_manage=True)


def access_vault(
    state: State,
    auth_db: AccountsStore,
    caller: Caller,
    name: str | None,
    need: AccessNeeded,
) -> VaultAccess:
    """The vault `name` (the main vault when it is left out) in the
    registry on `state` (`app.state`), after checking `caller` may use it
    the way `need` asks. The one decision REST (`api/deps.py`) and MCP
    (`mcp/context.py`) share; each maps its refusals to its own answer.

    Raises `VaultNotFoundError` for an unknown vault or one `caller_role`
    gives the caller no role in, and for a write whatever
    `check_writable` raises."""
    resolved = name or state.default_vault
    runtime: VaultRuntime | None = state.vaults.get(resolved)
    if runtime is not None and runtime.removed:
        runtime = None
    # A vault refused at startup (KTD16) is not served at all: its folder may
    # be a link or nested in another vault. Admins still see it, with its
    # reason, in `GET /api/vaults`.
    if runtime is not None and runtime.reason is not None:
        runtime = None
    role = caller_role(auth_db, caller, runtime) if runtime else None
    if runtime is None or role is None:
        raise VaultNotFoundError(resolved)
    access = VaultAccess(runtime=runtime, role=role)
    if need != "read":
        check_writable(access, need)
    return access


def check_writable(access: VaultAccess, need: AccessNeeded = "write") -> None:
    """Refuse a write the caller may not make there: `VaultReadOnlyError`
    for an account that may only read, `WriteAccessRequiredError` for one
    that may only propose when `need` is `write` (a move, a task change, an
    upload). `need` is `propose` for a create, edit or delete, which a
    propose account is routed on instead of refused. Also refuses a write
    to an extra vault that is not `ok`: its folder is missing
    (`VaultFolderMissingError`) or its index failed to start
    (`VaultFailedToStartError`). The main vault's missing folder is no
    refusal: its write recreates it, as a single-vault install always
    has. An extra vault's never is -- see `main.py`'s
    `_prepare_vault_folder`."""
    if not at_least(access.role, "propose"):
        raise VaultReadOnlyError("This vault is read-only")
    if not at_least(access.role, need):
        raise WriteAccessRequiredError
    runtime = access.runtime
    if runtime.config.is_default:
        # Its scan can fail in the background (KTD9): the vault is served
        # empty then, and refuses writes like an extra vault would.
        if not runtime.has_index:
            raise VaultFailedToStartError
        return
    if not runtime.config.root.is_dir():
        raise VaultFolderMissingError
    if not runtime.has_index:
        raise VaultFailedToStartError
