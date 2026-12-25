"""Emergency access: an admin reads a vault that no rule gives them, for some
hours, with a reason that its owners see.

It exists where `CEREBRUM_ADMINS_USE_EVERY_VAULT` is off. It is always in the
activity log, whether the log is on or not, in the same transaction, so there is
no access without an entry. It only reads: to change a note, get a rule."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from cerebrum.accounts.vault_identity import VAULT_ID_OF_KEY, require_vault_id
from cerebrum.activity import add_activity_entry, rest_channel
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock

MOST_HOURS = 24

# How long the owners of the vault see one after it ended.
SHOWN_FOR = timedelta(days=30)


class EmergencyAccess(BaseModel):
    user_id: int
    username: str
    # Whether it is the caller's own.
    is_mine: bool
    reason: str
    granted_at: datetime
    # When it ends, or ended.
    expires_at: datetime
    is_active: bool


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _log(
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str,
    action: str,
    detail: dict[str, object],
) -> None:
    """In the caller's transaction, whatever the log's switch says."""
    channel = rest_channel(caller)
    add_activity_entry(auth_db, caller, channel, vault, action, detail=detail)


def recent_emergency_access(
    auth_db: sqlite3.Connection, caller: Caller, key: str
) -> list[EmergencyAccess]:
    """Who reads the vault `key` names this way, or did in the last
    `SHOWN_FOR`, the newest first."""
    now = _now()
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT e.user_id, users.username, e.reason, e.granted_at, e.expires_at,"
            " e.user_id = ? AS is_mine, e.expires_at > ?"
            "  AND users.is_admin AND users.is_active AS is_active"
            " FROM emergency_access e JOIN users ON users.id = e.user_id"
            f" WHERE e.vault_id = {VAULT_ID_OF_KEY} AND e.expires_at > ?"
            " ORDER BY e.id DESC",
            (
                int(caller.user_id),
                now.isoformat(),
                key,
                (now - SHOWN_FOR).isoformat(),
            ),
        ).fetchall()
    return [EmergencyAccess(**row) for row in rows]


def take_emergency_access(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str,
    key: str,
    reason: str,
    hours: int,
) -> None:
    """Let `caller`, an admin, read the vault for `hours` from now. Another one
    ends the one before."""
    now = _now()
    until = (now + timedelta(hours=hours)).isoformat()
    user_id = int(caller.user_id)
    with auth_write_lock, auth_db:
        _end(auth_db, key, user_id)
        auth_db.execute(
            "DELETE FROM emergency_access WHERE expires_at <= ?",
            ((now - SHOWN_FOR).isoformat(),),
        )
        auth_db.execute(
            "INSERT INTO emergency_access"
            " (vault_id, user_id, reason, granted_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (require_vault_id(auth_db, key), user_id, reason, now.isoformat(), until),
        )
        detail: dict[str, object] = {"reason": reason, "expires_at": until}
        _log(auth_db, caller, vault, "emergency-access", detail)


def _end(auth_db: sqlite3.Connection, key: str, user_id: int) -> bool:
    """End a running one now; whether there was one. The caller holds the lock
    and the transaction."""
    now = _now().isoformat()
    cursor = auth_db.execute(
        "UPDATE emergency_access SET expires_at = ?"
        f" WHERE vault_id = {VAULT_ID_OF_KEY} AND user_id = ? AND expires_at > ?",
        (now, key, user_id, now),
    )
    return cursor.rowcount > 0


def end_emergency_access(
    auth_db: sqlite3.Connection, caller: Caller, vault: str, key: str, user_id: int
) -> None:
    """End it before its time, by the admin or an owner of the vault. One that is
    not running is no error."""
    detail: dict[str, object] = {"account_id": user_id}
    with auth_write_lock, auth_db:
        if _end(auth_db, key, user_id):
            _log(auth_db, caller, vault, "emergency-access-ended", detail)
