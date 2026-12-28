"""The activity log (R9-R12, KTD9, KTD10): one row in the accounts database
per note change or admin action, written after it succeeded, and a daily
prune of old rows. Note and admin actions are recorded while the log is on,
which the environment or an admin sets (`settings_store.py`); changes to
settings are recorded always. The prune always runs and follows the live
retention."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from psycopg.types.json import Jsonb

from cerebrum.accounts.sessions import forget_expired_sessions
from cerebrum.accounts.tokens import ApiTokenMeta
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore, Connection
from cerebrum.background import run_to_end
from cerebrum.history import recorder as history
from cerebrum.settings import get_settings
from cerebrum.settings_store import current_settings

logger = logging.getLogger(__name__)

Channel = Literal["web", "api", "mcp"]

PRUNE_BATCH_SIZE = 1000
READS_KEPT_DAYS = 90
PRUNE_INTERVAL_SECONDS = 24 * 60 * 60


def rest_channel(caller: Caller) -> Channel:
    """`web` for a browser session, `api` for a personal API token."""
    return "web" if caller.token_id is None else "api"


def rest_change(
    root: Path, caller: Caller, action: str
) -> AbstractContextManager[None]:
    """Around a REST route's change to notes: the vault's history learns whose
    change it is."""
    return history.change(root, action, caller.user_id, rest_channel(caller))


def add_activity_entry(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    conn: Connection,
    caller: Caller,
    channel: Channel,
    vault: str | None,
    action: str,
    path: str | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    """Insert one entry, whatever the log's on/off switch says. It lands
    with the change it describes (a settings change, which is always
    recorded). In a `writing()` block use this, not `record_activity`: that
    opens a block of its own, and only logs that it can't."""
    conn.execute(
        "INSERT INTO activity"
        " (at, user_id, token_id, channel, vault, action, path, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            datetime.now(UTC),
            int(caller.user_id),
            caller.token_id,
            channel,
            vault,
            action,
            path,
            None if detail is None else Jsonb(detail),
        ),
    )


def record_activity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: AccountsStore,
    caller: Caller,
    channel: Channel,
    vault: str | None,
    action: str,
    path: str | None = None,
    detail: dict[str, object] | None = None,
    *,
    always: bool = False,
) -> bool:
    """Add one entry for a change that already happened. A no-op while the
    log is off, unless `always`. Never raises: a failed insert is logged as a
    warning, since the change it describes has been made, and gives False.
    `detail` holds ids, names and old paths only -- never a token or invite, or
    a hash of one."""
    if not (always or current_settings().instance.activity_log.value):
        return True
    try:
        with auth_db.writing() as conn:
            add_activity_entry(conn, caller, channel, vault, action, path, detail)
    except Exception:  # noqa: BLE001 -- the change is made; logging must not fail it
        logger.warning("could not record %s in the activity log", action, exc_info=True)
        return False
    return True


def record_rest_activity(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: AccountsStore,
    caller: Caller,
    vault: str,
    action: str,
    path: str,
    detail: dict[str, object] | None = None,
) -> None:
    """`record_activity` for a REST note route: the channel follows the
    credential (`rest_channel`)."""
    record_activity(auth_db, caller, rest_channel(caller), vault, action, path, detail)


def token_limits(meta: ApiTokenMeta) -> dict[str, object]:
    """The end date and vaults of a new token, where it has them."""
    ends = meta.expires_at and meta.expires_at.isoformat()
    limits = {"expires_at": ends, "vaults": meta.vaults}
    return {name: value for name, value in limits.items() if value is not None}


def record_token_created(
    auth_db: AccountsStore, caller: Caller, account_id: int, meta: ApiTokenMeta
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
            **token_limits(meta),
        },
    )


def record_token_revoked(
    auth_db: AccountsStore, caller: Caller, account_id: int, token_id: int
) -> None:
    record_admin_activity(
        auth_db,
        caller,
        "token-revoked",
        detail={"account_id": account_id, "token_id": token_id},
    )


def record_admin_activity(
    auth_db: AccountsStore,
    caller: Caller,
    action: str,
    vault: str | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    """`record_activity` for an admin or token route: no note path, and the
    channel follows the credential (`rest_channel`). Where admins need a rule to
    read a vault it is always recorded: they can give one, to another account
    too."""
    record_activity(
        auth_db,
        caller,
        rest_channel(caller),
        vault=vault,
        action=action,
        detail=detail,
        always=not get_settings().cerebrum_admins_use_every_vault,
    )


def _delete_batch(auth_db: AccountsStore, cutoff: datetime, action: str | None) -> int:
    """Delete up to `PRUNE_BATCH_SIZE` entries older than `cutoff`, all or those
    of one `action`, holding
    the accounts lock for that batch only so sign-ins never wait behind a
    long delete. Returns how many were deleted."""
    with auth_db.writing() as conn:
        cursor = conn.execute(
            "DELETE FROM activity WHERE id IN"
            " (SELECT id FROM activity WHERE at < %s AND action = coalesce(%s, action)"
            " LIMIT %s)",
            (cutoff, action, PRUNE_BATCH_SIZE),
        )
        return cursor.rowcount


def prune_activity(
    auth_db: AccountsStore,
    retention_days: int | None,
    now: datetime | None = None,
    action: str | None = None,
) -> int:
    """Delete the entries older than `retention_days`, in batches, all or those
    of one `action`. A blank
    retention (`None`) keeps everything. Returns how many were deleted."""
    if retention_days is None:
        return 0
    try:
        cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    except OverflowError:
        # So many days back that no entry can be older: nothing to delete.
        return 0
    total = 0
    while True:
        deleted = _delete_batch(auth_db, cutoff, action)
        total += deleted
        if deleted < PRUNE_BATCH_SIZE:
            return total


def prune_to_current_retention(auth_db: AccountsStore) -> int:
    """One prune pass, with the retention in force now. Keep-forever skips
    the pass. It does not matter whether the log is on: entries already
    there are still pruned while it is off. Who read what is never kept longer
    than `READS_KEPT_DAYS`."""
    reads = prune_activity(auth_db, READS_KEPT_DAYS, action="read")
    return reads + prune_activity(auth_db, current_settings().activity_retention_days)


async def run_activity_prune(app: FastAPI) -> None:
    """Prune once at startup and then every 24 hours, until cancelled. Each
    pass reads the retention from the live settings, so a change made in the
    app applies at the next pass. One failed run is logged and the loop
    carries on."""
    while True:
        try:
            deleted = await run_to_end(prune_to_current_retention, app.state.auth_db)
            if deleted:
                logger.info("pruned %d old activity log entries", deleted)
            await run_to_end(forget_expired_sessions, app.state.auth_db)
        except Exception:  # noqa: BLE001 -- one bad run must not end the task
            logger.warning("activity log prune failed", exc_info=True)
        await asyncio.sleep(PRUNE_INTERVAL_SECONDS)
