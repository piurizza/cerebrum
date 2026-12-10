"""The activity log (R9-R12, KTD9, KTD10): one row in the accounts database
per note change or admin action, written after it succeeded, and a daily
prune of old rows. Off unless `CEREBRUM_ACTIVITY_LOG` is on."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import FastAPI

from cerebrum.accounts.tokens import ApiTokenMeta
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import get_settings

logger = logging.getLogger(__name__)

Channel = Literal["web", "api", "mcp"]

PRUNE_BATCH_SIZE = 1000
PRUNE_INTERVAL_SECONDS = 24 * 60 * 60


def rest_channel(caller: Caller) -> Channel:
    """`web` for a browser session, `api` for a personal API token."""
    return "web" if caller.token_id is None else "api"


def record_activity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: sqlite3.Connection,
    caller: Caller,
    channel: Channel,
    vault: str | None,
    action: str,
    path: str | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    """Add one entry for a change that already happened. A no-op while the
    log is off. Never raises: a failed insert is logged as a warning, since
    the change it describes has been made. `detail` holds ids, names and
    old paths only -- never a token or invite, or a hash of one."""
    if not get_settings().cerebrum_activity_log:
        return
    try:
        with auth_write_lock, auth_db:
            auth_db.execute(
                "INSERT INTO activity"
                " (at, user_id, token_id, channel, vault, action, path, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(),
                    int(caller.user_id),
                    caller.token_id,
                    channel,
                    vault,
                    action,
                    path,
                    None if detail is None else json.dumps(detail, sort_keys=True),
                ),
            )
    except Exception:  # noqa: BLE001 -- the change is made; logging must not fail it
        logger.warning("could not record %s in the activity log", action, exc_info=True)


def record_rest_activity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str,
    action: str,
    path: str,
    detail: dict[str, object] | None = None,
) -> None:
    """`record_activity` for a REST note route: the channel follows the
    credential (`rest_channel`)."""
    record_activity(auth_db, caller, rest_channel(caller), vault, action, path, detail)


def record_token_created(
    auth_db: sqlite3.Connection, caller: Caller, account_id: int, meta: ApiTokenMeta
) -> None:
    """A token was minted for `account_id`: its id and name, never the
    token itself."""
    record_admin_activity(
        auth_db,
        caller,
        "token-created",
        detail={
            "account_id": account_id,
            "token_id": meta.id,
            "token_name": meta.name,
            "read_only": meta.read_only,
        },
    )


def record_token_revoked(
    auth_db: sqlite3.Connection, caller: Caller, account_id: int, token_id: int
) -> None:
    record_admin_activity(
        auth_db,
        caller,
        "token-revoked",
        detail={"account_id": account_id, "token_id": token_id},
    )


def record_admin_activity(
    auth_db: sqlite3.Connection,
    caller: Caller,
    action: str,
    vault: str | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    """`record_activity` for an admin or token route: no note path, and the
    channel follows the credential (`rest_channel`)."""
    record_activity(auth_db, caller, rest_channel(caller), vault, action, detail=detail)


def _delete_batch(auth_db: sqlite3.Connection, cutoff: str) -> int:
    """Delete up to `PRUNE_BATCH_SIZE` entries older than `cutoff`, holding
    the accounts lock for that batch only so sign-ins never wait behind a
    long delete. Returns how many were deleted."""
    with auth_write_lock, auth_db:
        cursor = auth_db.execute(
            "DELETE FROM activity WHERE id IN"
            " (SELECT id FROM activity WHERE at < ? LIMIT ?)",
            (cutoff, PRUNE_BATCH_SIZE),
        )
        return cursor.rowcount


def prune_activity(
    auth_db: sqlite3.Connection, retention_days: int | None, now: datetime | None = None
) -> int:
    """Delete the entries older than `retention_days`, in batches. A blank
    retention (`None`) keeps everything. Returns how many were deleted."""
    if retention_days is None:
        return 0
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=retention_days)).isoformat()
    total = 0
    while True:
        deleted = _delete_batch(auth_db, cutoff)
        total += deleted
        if deleted < PRUNE_BATCH_SIZE:
            return total


async def run_activity_prune(app: FastAPI) -> None:
    """Prune once at startup and then every 24 hours, until cancelled. One
    failed run is logged and the loop carries on."""
    while True:
        try:
            deleted = await asyncio.to_thread(
                prune_activity,
                app.state.auth_db,
                get_settings().cerebrum_activity_retention_days,
            )
            if deleted:
                logger.info("pruned %d old activity log entries", deleted)
        except Exception:  # noqa: BLE001 -- one bad run must not end the task
            logger.warning("activity log prune failed", exc_info=True)
        await asyncio.sleep(PRUNE_INTERVAL_SECONDS)
