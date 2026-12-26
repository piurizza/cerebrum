from __future__ import annotations

import logging
import posixpath
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.convertors import StringConvertor, register_url_convertor

from cerebrum.accounts.vault_access import at_least
from cerebrum.activity import record_rest_activity, rest_change, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    get_vault_access,
    refuse_unknown_query,
    require_writable_vault,
)
from cerebrum.api.errors import Refusal
from cerebrum.api.trash import (
    note_refusals_as_http_errors,
    save_conflicts_as_http_errors,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.history.recorder import history_of
from cerebrum.history.versions import (
    HistoryError,
    VaultHistory,
    Version,
    is_beginning,
)
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.notes.models import Note
from cerebrum.notes.service import (
    decode_note,
    resolve_note_path,
    write_note_reporting_creation,
)
from cerebrum.notes.trash import list_trash
from cerebrum.read_log import record_read
from cerebrum.vaults import VaultAccess, VaultRuntime

logger = logging.getLogger(__name__)

router = APIRouter()

HISTORY_NEEDS_WRITE = "Reading older versions needs write access to the vault"
NO_HISTORY = "No history is kept for this vault"
CURSOR_TOO_OLD = "The history doesn't go back to this cursor. Start again without it."
NO_VERSION = "The history doesn't have this version, or not any more"

# SQLite's largest number is above it.
_NUMBER = "[1-9][0-9]{0,17}"
_VERSION_ID = f"^{_NUMBER}$"


class _VersionId(StringConvertor):
    """Leaves the notes in a folder named `history` to the note routes."""

    regex = _NUMBER


register_url_convertor("version_id", _VersionId())

_CHANGE_CURSOR = f"^{_NUMBER}-(0|{_NUMBER})-[0-9a-f]{{16}}$"
_CURSOR = f"^{_NUMBER}:"


class NoteVersion(BaseModel):
    id: str
    # Where the note was then. Reading the version takes this path.
    path: str
    at: datetime
    # None for a change that did not come through Cerebrum.
    user_id: int | None
    username: str | None
    # `web`, `api`, `mcp` or `outside`.
    channel: str
    # `create`, `edit`, `move`, `delete`, `restore`, `task-add`, `task-done`,
    # `task-undone`; `relink` when only links changed, as another note moved.
    action: str
    # The note was deleted, so there is no text to read or restore.
    deleted: bool
    moved_from: str | None
    # The note is at this path since, and its history goes on there.
    moved_to: str | None


class NoteHistory(BaseModel):
    """The newest version first."""

    versions: list[NoteVersion]
    # Pass as `cursor` for the next, older page; None on the last page.
    next_cursor: str | None


class NoteChange(BaseModel):
    """One change to one note. A move is two: the note is gone from its old
    path, and there at its new one."""

    path: str
    at: datetime
    # As in `NoteVersion`.
    channel: str
    action: str
    deleted: bool
    moved_from: str | None
    moved_to: str | None
    # Who made it, for callers with write access; None for the others, and for
    # a change that did not come through Cerebrum.
    user_id: int | None
    username: str | None


class NoteChanges(BaseModel):
    """The oldest change first."""

    changes: list[NoteChange]
    # Pass as `after` for what comes next.
    cursor: str
    # There are more already.
    more: bool


class NoteVersionText(BaseModel):
    id: str
    path: str
    content: str


class DeletedNote(BaseModel):
    path: str
    deleted_at: datetime
    # None for a delete that did not come through Cerebrum.
    username: str | None
    # The last version that had a text, to read or restore.
    version: str


class DeletedNotes(BaseModel):
    """`notes` holds at most the number asked for; `total` counts all."""

    total: int
    notes: list[DeletedNote]


class RestoreVersionRequest(BaseModel):
    id: str = Field(pattern=_VERSION_ID)
    # The version's own `path`, when the note was somewhere else then.
    path: str | None = None
    # The `version` of the note as it is now; null when there is no note.
    base_version: str | None


def get_history(access: VaultAccess = Depends(get_vault_access)) -> VaultHistory:
    """The vault's history, for an account that may write: an older version
    can hold what was removed since, like a note in the trash."""
    if not at_least(access.role, "write"):
        raise Refusal(403, HISTORY_NEEDS_WRITE, "more_access_needed")
    return get_change_history(access)


def get_change_history(
    access: VaultAccess = Depends(get_vault_access),
) -> VaultHistory:
    """The same for any account that may read, for what gives no text."""
    history = history_of(access.runtime.config.root)
    if history is None:
        raise HTTPException(status_code=404, detail=NO_HISTORY)
    return history


@router.get(
    "/changes",
    response_model=NoteChanges,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_changes(
    after: str | None = Query(
        None,
        pattern=_CHANGE_CURSOR,
        description="The `cursor` of the last answer. Without it, only a cursor.",
    ),
    limit: int = Query(200, ge=1, le=1000),
    access: VaultAccess = Depends(get_vault_access),
    history: VaultHistory = Depends(get_change_history),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> NoteChanges:
    """What changed in the vault since the last call, note by note, with
    nothing missed. A change that was still being made can come twice. Take a
    cursor first, then read the notes, then ask for the changes after it. 410
    when the cursor is older than what the history keeps: start again. Any
    reader may ask."""
    with _failures_as_http_errors():
        if after is None:
            return NoteChanges(changes=[], cursor=history.now(), more=False)
        found = history.after(after, limit)
    if found is None:
        raise HTTPException(status_code=410, detail=CURSOR_TOO_OLD)
    page, cursor, more = found
    may_write = at_least(access.role, "write")
    if page and after is not None and is_beginning(after) and not may_write:
        # A reader gets what happens from now on, not the names of the notes
        # deleted before.
        raise HTTPException(status_code=410, detail=CURSOR_TOO_OLD)
    names = _usernames(auth_db, (version.account for version in page))
    return NoteChanges(
        changes=[
            NoteChange.model_validate(
                _listed(version, names).model_dump(exclude={"id"})
                | ({} if may_write else {"user_id": None, "username": None})
            )
            for version in page
        ],
        cursor=cursor,
        more=more,
    )


@router.get(
    "/deleted-notes",
    response_model=DeletedNotes,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_deleted_notes(
    limit: int = Query(100, ge=1, le=500),
    history: VaultHistory = Depends(get_history),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> DeletedNotes:
    """The deleted notes that are in the history and not in the trash any
    more, the last deleted first. Needs write access."""
    with _failures_as_http_errors():
        found = history.deleted()
    in_trash = {
        note.original_path
        for note in list_trash(history.root, sys.maxsize, retention_days=0).notes
    }
    found = [
        note
        for note in found
        # On disk again, when the next scan has yet to see it.
        if note.path not in in_trash and not (history.root / note.path).exists()
    ]
    page = found[:limit]
    names = _usernames(auth_db, (note.account for note in page))
    return DeletedNotes(
        total=len(found),
        notes=[
            DeletedNote(
                path=note.path,
                deleted_at=datetime.fromtimestamp(note.at, UTC),
                username=names.get(note.account),
                version=str(note.last),
            )
            for note in page
        ],
    )


@router.get(
    "/notes/{path:path}/history",
    response_model=NoteHistory,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_note_versions(
    path: str,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(None, pattern=_CURSOR),
    history: VaultHistory = Depends(get_history),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> NoteHistory:
    """The versions of a note, the newest first, also under the paths it had
    before. A deleted note still has its history. Needs write access."""
    path, before = _checked(history, path), None
    if cursor is not None:
        number, _, path = cursor.partition(":")
        before = int(number)
    with _failures_as_http_errors():
        found = history.versions(path, before, limit + 1)
    page = found[:limit]
    names = _usernames(auth_db, (version.account for version in page))
    return NoteHistory(
        versions=[_listed(version, names) for version in page],
        # The next version says where to go on: this one can be a move.
        next_cursor=f"{found[limit].n + 1}:{found[limit].path}"
        if len(found) > limit
        else None,
    )


@router.get(
    "/notes/{path:path}/history/{version:version_id}",
    response_model=NoteVersionText,
    dependencies=[Depends(refuse_unknown_query)],
)
def get_note_version(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    path: str,
    version: str,
    history: VaultHistory = Depends(get_history),
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> NoteVersionText:
    """The text of one version. `path` is the version's own, as the list gives
    it. Needs write access."""
    with note_refusals_as_http_errors():
        path = _checked(history, path)
        text = _text(history, version, path)
    record_read(
        auth_db, caller, rest_channel(caller), vault, path, {"version": version}
    )
    return NoteVersionText(id=version, path=path, content=text)


@router.post(
    "/notes/{path:path}/history/restore",
    response_model=Note,
    dependencies=[Depends(require_writable_vault)],
)
def restore_note_version(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    path: str,
    body: RestoreVersionRequest,
    access: VaultAccess = Depends(get_vault_access),
    history: VaultHistory = Depends(get_history),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Note:
    """Saves the text of an older version as the note at `path`: a new
    version, so nothing is lost. 412 when the note isn't as `base_version`
    says. Images that were deleted since don't come back."""
    vault = access.runtime
    with note_refusals_as_http_errors():
        path = _checked(history, path)
        text = _text(history, body.id, _checked(history, body.path or path))
        with (
            save_conflicts_as_http_errors(),
            rest_change(vault.config.root, caller, "restore"),
        ):
            note, _ = write_note_reporting_creation(
                vault.config.root,
                path,
                text,
                must_not_exist=body.base_version is None,
                expected_version=body.base_version,
            )
    sync_note_in_index(vault.conn, vault.config.root, path)
    record_rest_activity(
        auth_db, caller, vault.config.name, "restore", path, {"version": body.id}
    )
    record_read(auth_db, caller, rest_channel(caller), vault, path)
    return note


def _checked(history: VaultHistory, path: str) -> str:
    """The one spelling of `path` the history knows, for a path a note can
    have."""
    with note_refusals_as_http_errors():
        resolve_note_path(history.root, path)
    return posixpath.normpath(path)


def _text(history: VaultHistory, version: str, path: str) -> str:
    with _failures_as_http_errors():
        content = history.text(int(version), path)
    if content is None:
        raise HTTPException(status_code=404, detail=NO_VERSION)
    return decode_note(content)


def _listed(version: Version, names: dict[str | None, str]) -> NoteVersion:
    return NoteVersion(
        id=str(version.n),
        path=version.path,
        at=datetime.fromtimestamp(version.at, UTC),
        user_id=None if version.account is None else int(version.account),
        username=names.get(version.account),
        channel=version.channel,
        action=version.action,
        deleted=version.deleted,
        moved_from=version.moved_from,
        moved_to=version.moved_to,
    )


def _usernames(
    auth_db: sqlite3.Connection, ids: Iterable[str | None]
) -> dict[str | None, str]:
    accounts = {account for account in ids if account is not None}
    marks = ", ".join("?" * len(accounts))
    with auth_write_lock:
        rows = auth_db.execute(
            f"SELECT id, username FROM users WHERE id IN ({marks})",  # noqa: S608
            [int(account) for account in accounts],
        ).fetchall()
    return {str(row["id"]): row["username"] for row in rows}


@contextmanager
def _failures_as_http_errors() -> Iterator[None]:
    try:
        yield
    except HistoryError as exc:
        logger.warning("the history could not be read: %s", exc)
        raise HTTPException(
            status_code=503, detail="The history can't be read now. Try again."
        ) from exc
