from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from typing import Literal

from starlette.datastructures import State

from cerebrum.accounts.vault_access import VaultRole, vault_role
from cerebrum.auth import Caller
from cerebrum.index.indexer import PendingRenameCache
from cerebrum.read_only import VaultFolderMissingError, VaultReadOnlyError
from cerebrum.settings import VaultConfig


@dataclass
class VaultRuntime:
    """One served vault while the app runs: its settings, its own index
    connection, and the watcher and backstop that keep that index current.
    The lifespan builds one per `Settings.vault_configs()` entry and keeps
    them in `app.state.vaults`, keyed by name."""

    config: VaultConfig
    conn: sqlite3.Connection
    # Shared by this vault's watcher and backstop (R9); never by two
    # vaults, so a rename can only pair within one vault.
    pending_renames: PendingRenameCache
    # None when the watcher is turned off or failed to start.
    watcher_task: asyncio.Task[None] | None = None
    backstop_task: asyncio.Task[None] | None = None
    # False for an extra vault whose index could not be opened or built at
    # startup (`main.py`): it is served empty from an in-memory index, with
    # no watcher, and refuses writes like a vault whose folder is missing.
    available: bool = True

    @property
    def ok(self) -> bool:
        """Whether the vault can be served right now: it started, and its
        folder is a folder. False is what `GET /api/vaults` reports as
        `ok: false` and the health check as `degraded`."""
        return self.available and self.config.root.is_dir()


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
    auth_db: sqlite3.Connection, caller: Caller, runtime: VaultRuntime
) -> VaultRole | None:
    """What `caller` may do in `runtime`'s vault: the account's role
    (`vault_role`, the one access rule), capped at `read` for a read-only
    token (KTD3). `None` when the account may not use the vault at all."""
    role = vault_role(auth_db, caller.user_id, runtime.config)
    if role is not None and caller.read_only:
        return "read"
    return role


def access_vault(
    state: State,
    auth_db: sqlite3.Connection,
    caller: Caller,
    name: str | None,
    need: Literal["read", "write"],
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
    role = caller_role(auth_db, caller, runtime) if runtime else None
    if runtime is None or role is None:
        raise VaultNotFoundError(resolved)
    access = VaultAccess(runtime=runtime, role=role)
    if need == "write":
        check_writable(access)
    return access


def check_writable(access: VaultAccess) -> None:
    """Refuse a write the caller may not make there (`VaultReadOnlyError`),
    or to an extra vault that is not `ok`: its folder is missing
    (`VaultFolderMissingError`) or its index failed to start
    (`VaultFailedToStartError`). The main vault's missing folder is no
    refusal: its write recreates it, as a single-vault install always
    has. An extra vault's never is -- see `main.py`'s
    `_prepare_vault_folder`."""
    if access.role != "write":
        raise VaultReadOnlyError("This vault is read-only")
    runtime = access.runtime
    if runtime.config.is_default:
        return
    if not runtime.config.root.is_dir():
        raise VaultFolderMissingError
    if not runtime.available:
        raise VaultFailedToStartError
