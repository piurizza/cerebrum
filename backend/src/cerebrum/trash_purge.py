"""The periodic job that removes deleted notes older than the retention."""

from __future__ import annotations

import asyncio
import logging

from fastapi import FastAPI

from cerebrum.background import run_to_end
from cerebrum.notes.trash import purge_expired
from cerebrum.settings import get_settings

logger = logging.getLogger(__name__)

PURGE_INTERVAL_SECONDS = 24 * 60 * 60


def purge_every_vault(app: FastAPI) -> None:
    """One pass. A read-only vault is skipped, as a purge is a write; so is
    one that isn't served. One vault's failure doesn't stop the others."""
    days = get_settings().cerebrum_trash_retention_days
    for runtime in list(app.state.vaults.values()):
        config = runtime.config
        if config.read_only or not runtime.available or not config.root.is_dir():
            continue
        try:
            removed = purge_expired(config.root, days)
        except Exception:  # noqa: BLE001 -- the other vaults still need their pass
            logger.warning("trash purge failed in %r", config.name, exc_info=True)
            continue
        if removed:
            logger.info("removed %d old deleted notes in %r", removed, config.name)


async def run_trash_purge(app: FastAPI) -> None:
    """Purge once at startup and then every 24 hours, until cancelled."""
    while True:
        try:
            await run_to_end(purge_every_vault, app)
        except Exception:  # noqa: BLE001 -- one bad run must not end the task
            logger.warning("trash purge failed", exc_info=True)
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
