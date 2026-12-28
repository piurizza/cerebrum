"""Following what another server process changed: the settings an admin saved and the
vaults created, removed and restored.

The database counts these changes (`instance.changes`). Each request reads the count
together with its credential, and a process that is behind catches up before it goes
on: whoever creates a vault at one process can use it at the next, and whoever loses
a removed one loses it everywhere at once. Notes and rules need none of this: they
are read from the disk and the database each time."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psycopg
from fastapi import FastAPI

from cerebrum.auth_db import AccountsStore
from cerebrum.runtime_vaults import follow_vaults, live_runtime_vaults

logger = logging.getLogger(__name__)

# For a process that nobody asks anything: its background tasks go by the settings too.
LOOK_SECONDS = 1.0


@dataclass(frozen=True)
class _Known:
    changes: int
    # The row and the times it was restored, by the vault's name.
    vaults: dict[str, tuple[int, int]]


class Follower:
    def __init__(self, app: FastAPI, auth_db: AccountsStore) -> None:
        """Before the settings and the vaults are read: what changes while they are
        is then read again."""
        self._app = app
        self._auth_db = auth_db
        self._followed = auth_db.read_changes()
        self._running: asyncio.Task[None] | None = None
        # Removed vaults whose tasks are still stopping.
        self._stopping: set[asyncio.Task[None]] = set()
        # Of its own: every request may wait for this, and in the pool that all share
        # it would wait for the scans of the folders. `vaults_lock` lets one in.
        self._threads = ThreadPoolExecutor(1, "cerebrum-follow")
        # Another, to wait for the other processes (`runtime_vaults.py`).
        self.waiting = ThreadPoolExecutor(1, "cerebrum-wait")

    async def catch_up(self) -> None:
        """Until this process has all that its requests have seen of the database."""
        while self._followed < self._auth_db.changes_seen:
            await self._follow_once()

    async def _follow_once(self) -> None:
        if self._running is None:
            self._running = asyncio.create_task(self._follow())
        # The others wait for it too, so it goes on when this request is dropped.
        await asyncio.shield(self._running)

    async def _follow(self) -> None:
        try:
            async with self._app.state.vaults_lock:
                await self.follow_locked()
        finally:
            self._running = None

    async def follow_locked(self) -> None:
        """`catch_up` for whoever holds `vaults_lock`, whatever was seen."""
        seen = self._auth_db.changes_seen
        known = await self.in_thread(self._read)
        if known.changes < seen:
            # Or `catch_up` would wait for the rest for ever.
            self._auth_db.saw_less(known.changes, seen)
        if known.changes == self._followed:
            return
        await follow_vaults(self._app, self._auth_db, known.vaults)
        self._followed = known.changes

    async def in_thread[T](self, work: Callable[[], T]) -> T:
        """For what is done with `vaults_lock` held."""
        return await asyncio.get_running_loop().run_in_executor(self._threads, work)

    def finish(self, stopping: Coroutine[None, None, None]) -> asyncio.Task[None]:
        """What is left to do for a removed vault, which can take a while."""
        task = asyncio.create_task(stopping)
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)
        return task

    def _read(self) -> _Known:
        # The count first: a change made between the two is then followed again.
        changes = self._auth_db.read_changes()
        return _Known(changes, live_runtime_vaults(self._auth_db))

    async def run(self) -> None:
        """Until cancelled."""
        while True:
            await asyncio.sleep(LOOK_SECONDS)
            try:
                changes = await self.in_thread(self._auth_db.read_changes)
                await self.catch_up()
                if changes < self._followed:
                    await self._follow_once()
            except psycopg.Error as exc:
                logger.warning("could not look for changed settings: %s", exc)
            except Exception:  # noqa: BLE001 -- the next look may do
                logger.warning("could not take over a change", exc_info=True)

    async def stop(self) -> None:
        """Waits for what is under way, before the indexes close."""
        if self._running is not None:
            await asyncio.gather(self._running, return_exceptions=True)
        await asyncio.gather(*self._stopping, return_exceptions=True)
        self._threads.shutdown()
        self.waiting.shutdown()
