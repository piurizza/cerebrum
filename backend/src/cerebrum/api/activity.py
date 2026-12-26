"""Browse and export the activity log (R13, KTD9). Admin only, and refused
for a read-only token whatever the account (`require_admin`)."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from cerebrum.accounts.vault_access import admins_use_every_vault
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    refuse_unknown_query,
    require_admin,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings_store import current_settings
from cerebrum.vaults import VaultRuntime, caller_role

router = APIRouter(dependencies=[Depends(require_admin)])

# Rows per page of the JSON list by default, and at most.
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
# Rows per read of the CSV download: the accounts lock is taken once per
# page, so a long export never holds it for the whole file.
CSV_PAGE_SIZE = 500

CSV_HEADER = [
    "time",
    "account",
    "token",
    "channel",
    "vault",
    "action",
    "path",
    "detail",
]
# A cell starting with one of these is read as a formula by a spreadsheet.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

_SELECT = (
    "SELECT a.id, a.at, a.user_id, u.username, u.is_active, a.token_id,"
    " t.name AS token_name, t.revoked_at, a.channel, a.vault, a.action, a.path,"
    " a.detail"
    " FROM activity a"
    " JOIN users u ON u.id = a.user_id"
    " LEFT JOIN api_tokens t ON t.id = a.token_id"
)


# The log without the paths and tags of notes in vaults that aren't in `:readable`,
# for the filter by path too. What an admin set in such a vault stays.
_UNREADABLE = "vault NOT IN (SELECT value FROM json_each(:readable))"
_HIDDEN = f"(path IS NOT NULL OR action = 'tag-rename') AND {_UNREADABLE}"
_WITHOUT_PATHS = (
    "SELECT id, at, user_id, token_id, channel, vault, action,"
    f" CASE WHEN {_HIDDEN} THEN NULL ELSE path END AS path,"
    f" CASE WHEN {_HIDDEN} THEN NULL ELSE detail END AS detail"
    " FROM activity"
)


def readable_vaults(
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> list[str] | None:
    """The vaults whose notes the admin may read, or `None` for every one."""
    if admins_use_every_vault():
        return None
    vaults: dict[str, VaultRuntime] = request.app.state.vaults
    return [
        name
        for name, runtime in vaults.items()
        if caller_role(auth_db, caller, runtime) is not None
    ]


class ActivityEntry(BaseModel):
    id: int
    # UTC ISO timestamp.
    at: str
    user_id: int
    username: str
    # False once the account was deactivated (its rows are kept).
    user_active: bool
    # None for a browser session.
    token_id: int | None
    token_name: str | None
    # UTC ISO timestamp of the token's revocation, if it was revoked.
    token_revoked_at: str | None
    channel: str
    vault: str | None
    action: str
    # None too where the admin may not read the vault.
    path: str | None
    # What the action recorded besides the path, such as `{field, old, new}`
    # for a settings change; None when nothing was, or it can't be read.
    detail: dict[str, object] | None


class ActivityPage(BaseModel):
    entries: list[ActivityEntry]
    # Pass as `cursor` for the next, older page; None on the last page.
    next_cursor: int | None
    # Whether new entries are being recorded (the live setting).
    enabled: bool
    # Days an entry is kept (the live setting; None: kept forever).
    retention_days: int | None


@dataclass(frozen=True)
class ActivityFilters:
    vault: str | None
    user_id: int | None
    since: str | None
    until: str | None
    action: str | None = None
    path: str | None = None


def _utc_iso(value: datetime | None) -> str | None:
    """`value` as the UTC ISO text the log stores its times in; a time
    without an offset counts as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def activity_filters(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    vault: str | None = Query(default=None, description="Only this vault."),
    user_id: int | None = Query(default=None, description="Only this account."),
    since: datetime | None = Query(
        default=None, description="Only entries at or after this UTC ISO time."
    ),
    until: datetime | None = Query(
        default=None, description="Only entries before this UTC ISO time."
    ),
    action: str | None = Query(
        default=None,
        description="Only this action, such as `delete`. Reads, where a vault logs"
        " them, are given only for `read`.",
    ),
    path: str | None = Query(
        default=None,
        description="Only entries whose note path starts with this. A move"
        " also matches by the path the note had before.",
    ),
) -> ActivityFilters:
    return ActivityFilters(
        vault, user_id, _utc_iso(since), _utc_iso(until), action, path
    )


# An entry about a note whose path starts with `:path`, a move's old path
# (`{"from": ...}` in its detail) included. `substr` and not `LIKE`, which
# ignores case and gives `%` and `_` a meaning.
_PATH_CLAUSE = (
    "(substr(a.path, 1, length(:path)) = :path OR (a.action = 'move'"
    " AND substr(CASE WHEN json_valid(a.detail)"
    " THEN json_extract(a.detail, '$.from') END, 1, length(:path)) = :path))"
)


def _query_page(
    auth_db: sqlite3.Connection,
    filters: ActivityFilters,
    cursor: int | None,
    limit: int,
    readable: list[str] | None,
) -> list[sqlite3.Row]:
    """Up to `limit` entries older than `cursor`, newest first. With `readable`,
    entries about a note in another vault say nothing about it."""
    params = {
        **asdict(filters),
        "cursor": cursor,
        "limit": limit,
        "readable": json.dumps(readable),
    }
    select = _SELECT
    if readable is not None:
        select = select.replace("FROM activity a", f"FROM ({_WITHOUT_PATHS}) a")
    clauses = [
        clause
        for name, clause in (
            ("vault", "a.vault = :vault"),
            ("user_id", "a.user_id = :user_id"),
            ("since", "a.at >= :since"),
            ("until", "a.at < :until"),
            ("action", "a.action = :action"),
            ("path", _PATH_CLAUSE),
            ("cursor", "a.id < :cursor"),
        )
        if params[name] is not None
    ]
    if filters.action is None:
        # Many, so only for who asks for them.
        clauses.append("a.action <> 'read'")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    with auth_write_lock:
        return auth_db.execute(
            f"{select}{where} ORDER BY a.id DESC LIMIT :limit",  # noqa: S608 -- fixed clauses
            params,
        ).fetchall()


def _detail(row: sqlite3.Row) -> dict[str, object] | None:
    """The stored JSON detail as an object; None when absent, unparseable
    or not an object."""
    if not row["detail"]:
        return None
    try:
        parsed = json.loads(row["detail"])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _entry(row: sqlite3.Row) -> ActivityEntry:
    return ActivityEntry(
        id=row["id"],
        at=row["at"],
        user_id=row["user_id"],
        username=row["username"],
        user_active=bool(row["is_active"]),
        token_id=row["token_id"],
        token_name=row["token_name"],
        token_revoked_at=row["revoked_at"],
        channel=row["channel"],
        vault=row["vault"],
        action=row["action"],
        path=row["path"],
        detail=_detail(row),
    )


@router.get(
    "/activity",
    response_model=ActivityPage,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_activity(
    filters: ActivityFilters = Depends(activity_filters),
    cursor: int | None = Query(
        default=None, description="`next_cursor` of the previous page."
    ),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    readable: list[str] | None = Depends(readable_vaults),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> ActivityPage:
    rows = _query_page(auth_db, filters, cursor, limit + 1, readable)
    page = rows[:limit]
    settings = current_settings()
    return ActivityPage(
        entries=[_entry(row) for row in page],
        next_cursor=page[-1]["id"] if len(rows) > limit else None,
        enabled=settings.instance.activity_log.value,
        retention_days=settings.activity_retention_days,
    )


def neutralise_formula(cell: str) -> str:
    """Keep a spreadsheet from running `cell` as a formula: a leading `'`
    on one that starts with `=`, `+`, `-`, `@`, a tab or a carriage return."""
    return f"'{cell}" if cell.startswith(_FORMULA_STARTS) else cell


def _csv_cells(row: sqlite3.Row) -> list[str]:
    account = row["username"] + ("" if row["is_active"] else " (deactivated)")
    if row["token_id"] is None:
        token = "session"
    elif row["revoked_at"]:
        token = f"{row['token_name']} (revoked {row['revoked_at'][:10]})"
    else:
        token = row["token_name"]
    cells = [
        row["at"],
        account,
        token,
        row["channel"],
        row["vault"] or "",
        row["action"],
        row["path"] or "",
        row["detail"] or "",
    ]
    return [neutralise_formula(cell) for cell in cells]


def _csv_chunks(
    auth_db: sqlite3.Connection, filters: ActivityFilters, readable: list[str] | None
) -> Iterator[str]:
    """The export as text, one chunk per page of rows, newest first. Each
    page is read under the accounts lock and the lock is let go before the
    chunk is sent, so a slow client never holds it."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_HEADER)
    cursor: int | None = None
    while True:
        rows = _query_page(auth_db, filters, cursor, CSV_PAGE_SIZE, readable)
        for row in rows:
            writer.writerow(_csv_cells(row))
        yield buffer.getvalue()
        if len(rows) < CSV_PAGE_SIZE:
            return
        buffer.seek(0)
        buffer.truncate()
        cursor = rows[-1]["id"]


@router.get("/activity.csv", dependencies=[Depends(refuse_unknown_query)])
def export_activity(
    filters: ActivityFilters = Depends(activity_filters),
    readable: list[str] | None = Depends(readable_vaults),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> StreamingResponse:
    return StreamingResponse(
        _csv_chunks(auth_db, filters, readable),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="activity.csv"'},
    )
