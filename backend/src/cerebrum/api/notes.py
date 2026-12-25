from __future__ import annotations

import logging
import sqlite3
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel

from cerebrum.accounts.vault_access import at_least
from cerebrum.activity import record_rest_activity
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    get_vault_access,
    refuse_proposal,
    refuse_unknown_query,
    require_proposable_vault,
    require_writable_vault,
)
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    LimitParam,
    set_next_cursor,
)
from cerebrum.auth import Caller
from cerebrum.index.indexer import remove_note as remove_note_from_index
from cerebrum.index.indexer import upsert_note as upsert_note_in_index
from cerebrum.index.paging import list_notes_page
from cerebrum.index.problems import list_note_problems
from cerebrum.notes.models import Note, NoteMeta, NoteProblems
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    delete_note,
    move_note,
    read_note,
    write_note_reporting_creation,
)
from cerebrum.vaults import VaultAccess, VaultRuntime

logger = logging.getLogger(__name__)

router = APIRouter()


class MoveNoteRequest(BaseModel):
    new_path: str
    title: str | None = None


@router.get(
    "/notes",
    response_model=list[NoteMeta],
    responses=NEXT_CURSOR_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
# The arguments are the filters and the page, each optional.
def list_all_notes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    response: Response,
    folder: str = Query("", description="Only this folder, subfolders included."),
    changed_since: datetime | None = Query(
        None,
        description=(
            "Only notes whose file is dated at this time or later, such as "
            "`2026-12-01T08:00:00Z`; UTC when it has no offset. Not for "
            "keeping a copy in step: it can't show deletions, and a file "
            "restored or synced with an older date doesn't count."
        ),
    ),
    limit: LimitParam = None,
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[NoteMeta]:
    page = list_notes_page(
        vault.conn,
        limit=limit,
        cursor=cursor,
        folder=folder,
        changed_since=changed_since,
    )
    set_next_cursor(response, page.next_cursor)
    return page.notes


@router.get(
    "/note-problems",
    response_model=NoteProblems,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_problems(
    limit: int = Query(100, ge=1, le=500),
    vault: VaultRuntime = Depends(get_vault),
) -> NoteProblems:
    """The notes that need repair, by path, each with what is wrong: broken
    frontmatter, text that isn't UTF-8, or a file the server may not read.
    Apart from the last, they are listed and searchable by what could be
    read of them."""
    return list_note_problems(vault.conn, limit)


@router.get("/notes/{path:path}", response_model=Note)
def get_note(path: str, vault: VaultRuntime = Depends(get_vault)) -> Note:
    try:
        return read_note(vault.config.root, path)
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put(
    "/notes/{path:path}",
    response_model=Note,
    dependencies=[Depends(require_proposable_vault)],
)
# Each argument is a path, header or dependency FastAPI injects.
async def put_note(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    path: str,
    request: Request,
    vault: VaultRuntime = Depends(get_vault),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
    x_base_version: str | None = Header(
        default=None,
        alias="X-Base-Version",
        description=(
            "The `version` the note had when it was loaded. The save is "
            "refused with 412 if the note changed or was deleted since."
        ),
    ),
    x_create_only: str | None = Header(
        default=None,
        alias="X-Create-Only",
        description="`1` to refuse the save with 412 if a note already exists.",
    ),
) -> Note:
    if not at_least(access.role, "write"):
        # The seam for a propose account's create or edit (R6): merge
        # requests replace this refusal (`proposals.py`).
        refuse_proposal()
    # Custom headers rather than If-Match/If-None-Match: nginx's
    # not-modified filter evaluates those itself, and on a proxied 200
    # without an ETag it can turn a save that already happened into a 412.
    if x_create_only not in (None, "1"):
        raise HTTPException(status_code=400, detail="X-Create-Only must be 1")
    raw_content = (await request.body()).decode("utf-8")
    try:
        note, created = write_note_reporting_creation(
            vault.config.root,
            path,
            raw_content,
            must_not_exist=x_create_only == "1",
            expected_version=x_base_version,
        )
    except NoteAlreadyExistsError as exc:
        raise HTTPException(
            status_code=412, detail=f"A note already exists at {exc}"
        ) from exc
    except NoteVersionConflictError as exc:
        raise HTTPException(
            status_code=412, detail="The note changed since it was loaded"
        ) from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # The file (source of truth) is already saved. An index-write failure
    # here must not turn a successful save into a misleading error
    # response -- the index is a disposable cache and self-heals on the
    # next startup rescan (see SPEC.md).
    try:
        upsert_note_in_index(vault.conn, vault.config.root, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception("Failed to update index for %s after a successful write", path)
    record_rest_activity(
        auth_db,
        caller,
        vault.config.name,
        "create" if created else "edit",
        path,
    )
    return note


@router.delete(
    "/notes/{path:path}",
    status_code=204,
    dependencies=[Depends(require_proposable_vault)],
)
def delete_note_endpoint(
    path: str,
    vault: VaultRuntime = Depends(get_vault),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Response:
    if not at_least(access.role, "write"):
        # The seam for a propose account's delete (R6): merge requests
        # replace this refusal (`proposals.py`).
        refuse_proposal()
    try:
        delete_note(vault.config.root, path)
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc

    try:
        remove_note_from_index(vault.conn, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception(
            "Failed to update index for %s after a successful delete", path
        )
    record_rest_activity(auth_db, caller, vault.config.name, "delete", path)
    return Response(status_code=204)


@router.post(
    "/notes/{path:path}/move",
    response_model=Note,
    dependencies=[Depends(require_writable_vault)],
)
def move_note_endpoint(
    path: str,
    body: MoveNoteRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Note:
    try:
        note, retargeted_paths = move_note(
            vault.config.root, path, body.new_path, title=body.title
        )
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except NoteAlreadyExistsError as exc:
        raise HTTPException(
            status_code=409, detail=f"A note already exists at {exc}"
        ) from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # The file(s) (source of truth) are already saved -- the moved note
    # itself, plus any other note whose links were retargeted. An
    # index-write failure here must not turn a successful move into a
    # misleading error response -- the index is a disposable cache and
    # self-heals on the next startup rescan (see SPEC.md).
    try:
        remove_note_from_index(vault.conn, path)
        upsert_note_in_index(vault.conn, vault.config.root, body.new_path)
        for retargeted_path in retargeted_paths:
            upsert_note_in_index(vault.conn, vault.config.root, retargeted_path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception(
            "Failed to update index after moving %s to %s", path, body.new_path
        )
    # One entry, whatever number of notes had their links retargeted.
    record_rest_activity(
        auth_db,
        caller,
        vault.config.name,
        "move",
        body.new_path,
        {"from": path},
    )
    return note
