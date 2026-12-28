"""What only one of the server processes does: watching the folders, building the
indexes, the vectors and the word indexes, scanning for the history, and clearing up.

The first process that locks "duties" (`notes/file_lock.py`) has them until it ends.
The system then drops the lock, and another process takes over within a second. All
the others answer requests, and write what they save to the index themselves."""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import os
import signal
import threading
import time
from collections.abc import Callable

from fastapi import FastAPI

from cerebrum.background import run_to_end
from cerebrum.index.db import note_written
from cerebrum.index.index_file import IndexFile
from cerebrum.notes import file_lock
from cerebrum.runtime_vaults import reopen_vaults
from cerebrum.search import embeddings
from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

LOOK_SECONDS = 1.0
# As the worker does at first.
ASK_SECONDS = 30.0

_NO_EMBEDDINGS = "the embeddings endpoint is down"


def end_with_main_process() -> None:
    """Stops this process, one of several, once the one that started it is gone:
    killed, it can't stop them, and they would go on and keep the port."""
    main = multiprocessing.parent_process()
    if main is None:
        return

    def wait() -> None:
        main.join()
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=wait, name="cerebrum-main-gone", daemon=True).start()


class Duties:
    def __init__(self, app: FastAPI, start: Callable[[], None]) -> None:
        self._app = app
        self._start = start
        self.mine = False

    def take(self) -> bool:
        """Begin, unless another process has them. The caller holds `vaults_lock`, or
        nobody else runs yet."""
        if not file_lock.raise_flag("duties"):
            return False
        self.mine = True
        self._start()
        return True

    async def run(self) -> None:
        """Until cancelled."""
        while True:
            await asyncio.sleep(LOOK_SECONDS)
            try:
                if self.mine:
                    await self._look_for_saves()
                async with self._app.state.vaults_lock:
                    if not self.mine and self.take():
                        logger.info("this process now does the background work")
                    await reopen_vaults(self._app)
            except Exception:  # noqa: BLE001 -- the next look may do
                logger.warning("the background work failed", exc_info=True)

    async def _look_for_saves(self) -> None:
        """The vectors and the word index follow what this process writes. Here they
        learn of what the others wrote."""
        runtimes: list[VaultRuntime] = list(self._app.state.vaults.values())
        indexes = [one.index for one in runtimes if not one.removed]
        if await run_to_end(_changed_elsewhere, indexes):
            note_written()


async def run_outage_watch(app: FastAPI) -> None:
    """Until cancelled: tell the other processes that the embeddings endpoint is down
    (`embeddings_are_down`). Without the worker, nobody here would ask it again."""
    ask_at = 0.0
    while embeddings.configured():
        await asyncio.sleep(LOOK_SECONDS)
        if not embeddings.is_down():
            file_lock.lower_flag(_NO_EMBEDDINGS)
            ask_at = 0.0
            continue
        file_lock.raise_flag(_NO_EMBEDDINGS)
        now = time.monotonic()
        if ask_at == 0.0:
            ask_at = now + ASK_SECONDS
        elif now >= ask_at and app.state.embedding_worker is None:
            try:
                await asyncio.to_thread(embeddings.check)
            except embeddings.EmbeddingsUnavailableError:
                pass
            except Exception:  # noqa: BLE001 -- the next time may do
                logger.warning("could not ask for embeddings", exc_info=True)
            ask_at = time.monotonic() + ASK_SECONDS


def embeddings_are_down() -> bool:
    """For any process of the server."""
    return embeddings.is_down() or file_lock.is_flagged(_NO_EMBEDDINGS)


def _changed_elsewhere(indexes: list[IndexFile]) -> bool:
    # Each has to be asked, to remember what it saw.
    return True in [index.changed_elsewhere() for index in indexes]
