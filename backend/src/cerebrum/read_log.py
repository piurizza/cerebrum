"""Who read which note, for the vaults where an admin switched that on. The
entries are in the activity log, whether or not that records changes."""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
from datetime import UTC, datetime, timedelta

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import VAULT_ID_OF_KEY, require_vault_id
from cerebrum.activity import Channel, add_activity_entry
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

# The same note read again by the same account and token within this time is one
# read: the web app loads a note again when its window comes back.
_ONE_READ = timedelta(minutes=10)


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
            # What was read just before it was switched off counts again.
            conn.execute("DELETE FROM lately_read")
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
    name = runtime.config.name
    if path is not None:
        # `x/../a.md` is the note `a.md`.
        path = posixpath.normpath(path)
    read = (caller.user_id, caller.token_id, name, path, *(detail or {}).values())
    key = hashlib.sha256(json.dumps(read).encode()).digest()
    try:
        now = datetime.now(UTC)
        with auth_db.reading() as conn:
            is_new = conn.execute(
                f"SELECT 1 FROM read_logs WHERE vault_id = {VAULT_ID_OF_KEY}"
                " AND NOT EXISTS"
                " (SELECT 1 FROM lately_read WHERE key = %s AND at > %s AND at <= %s)",
                (rule_key(runtime.config), key, now - _ONE_READ, now),
            ).fetchone()
        if is_new is None:
            return
        with auth_db.writing() as conn:
            now = datetime.now(UTC)
            # Also those from later than now: the clock was put back.
            conn.execute(
                "DELETE FROM lately_read WHERE at <= %s OR at > %s",
                (now - _ONE_READ, now),
            )
            noted = conn.execute(
                "INSERT INTO lately_read (key, at) VALUES (%s, %s)"
                " ON CONFLICT DO NOTHING",
                (key, now),
            )
            # Unless another request just did.
            if noted.rowcount > 0:
                add_activity_entry(conn, caller, channel, name, "read", path, detail)
    except Exception:  # noqa: BLE001 -- the text was given; logging must not fail it
        logger.warning("could not log a read", exc_info=True)
