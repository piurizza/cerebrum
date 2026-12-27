"""Who read which note, for the vaults where an admin switched that on. The
entries are in the activity log, whether or not that records changes."""

from __future__ import annotations

import logging
import posixpath
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

import psycopg

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import VAULT_ID_OF_KEY, require_vault_id
from cerebrum.activity import Channel, record_activity
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

# The same note read again by the same account and token within this time is one
# read: the web app loads a note again when its window comes back.
_ONE_READ_SECONDS = 10 * 60
_MOST_KEPT = 10_000

_lately: OrderedDict[tuple[object, ...], float] = OrderedDict()
_lock = threading.Lock()


def logs_reads(auth_db: AccountsStore, key: str) -> bool:
    with auth_db.reading() as conn:
        row = conn.execute(
            f"SELECT 1 FROM read_logs WHERE vault_id = {VAULT_ID_OF_KEY}",
            (key,),
        ).fetchone()
    return row is not None


def set_logs_reads(auth_db: AccountsStore, key: str, logs: bool) -> bool:
    """Whether that changed anything."""
    with auth_db.writing() as conn:
        vault_id = require_vault_id(conn, key)
        if logs:
            done = conn.execute(
                "INSERT INTO read_logs (vault_id, since) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                (vault_id, datetime.now(UTC)),
            )
        else:
            done = conn.execute(
                "DELETE FROM read_logs WHERE vault_id = %s", (vault_id,)
            )
        return done.rowcount > 0


def record_read(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: AccountsStore,
    caller: Caller,
    channel: Channel,
    runtime: VaultRuntime,
    path: str | None,
    detail: dict[str, object] | None = None,
) -> None:
    """Log that `caller` was given the text at `path`, where the vault logs
    reads. Without a path: that of any note. Never raises."""
    try:
        if not logs_reads(auth_db, rule_key(runtime.config)):
            return
    except psycopg.Error:
        logger.warning("could not tell whether the vault logs reads", exc_info=True)
        return
    name = runtime.config.name
    if path is not None:
        # `x/../a.md` is the note `a.md`.
        path = posixpath.normpath(path)
    read = (caller.user_id, caller.token_id, name, path, *(detail or {}).values())
    if _was_read_lately(read):
        return
    if not record_activity(
        auth_db, caller, channel, name, "read", path=path, detail=detail, always=True
    ):
        with _lock:
            _lately.pop(read, None)


def _was_read_lately(read: tuple[object, ...]) -> bool:
    now = time.monotonic()
    with _lock:
        while _lately and (
            len(_lately) >= _MOST_KEPT
            or now - next(iter(_lately.values())) > _ONE_READ_SECONDS
        ):
            _lately.popitem(last=False)
        if read in _lately:
            return True
        _lately[read] = now
        return False


def forget_reads() -> None:
    """For a test, and when a vault's log is switched on."""
    with _lock:
        _lately.clear()
