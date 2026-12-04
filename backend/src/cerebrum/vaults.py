from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass

from cerebrum.index.indexer import PendingRenameCache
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
