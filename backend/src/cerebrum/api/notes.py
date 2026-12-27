from __future__ import annotations

import logging
import posixpath

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from cerebrum.accounts.vault_access import at_least
from cerebrum.activity import record_rest_activity, rest_change, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_scope,
    get_vault,
    get_vault_access,
    refuse_unknown_query,
    require_proposable_vault,
    require_writable_vault,
)
from cerebrum.api.errors import Refusal
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    LimitParam,
    set_next_cursor,
)
from cerebrum.api.proposals import PROPOSED, propose_delete, propose_save
from cerebrum.api.trash import (
    check_may_read_trash,
    note_refusals_as_http_errors,
    save_conflicts_as_http_errors,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import move_in_index, sync_note_in_index
from cerebrum.index.indexer import remove_note as remove_note_from_index
from cerebrum.index.indexer import upsert_note as upsert_note_in_index
from cerebrum.index.paging import list_notes_page
from cerebrum.index.problems import list_note_problems
from cerebrum.index.properties import PropertyKey, list_property_keys
from cerebrum.index.relinking import notes_to_relink
from cerebrum.index.scope import NoteScope
from cerebrum.notes.models import Note, NoteMeta, NoteProblems
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteNotFoundError,
    move_note,
    read_note,
    write_note_reporting_creation,
)
from cerebrum.notes.trash import discard_note, in_trash, restore_note, restores_to
from cerebrum.proposals import Proposal, follow_move
from cerebrum.read_log import record_read
from cerebrum.settings import get_settings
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
def list_all_notes(
    response: Response,
    scope: NoteScope = Depends(get_scope),
    limit: LimitParam = None,
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[NoteMeta]:
    page = list_notes_page(
        vault.index,
        limit=limit,
        cursor=cursor,
        scope=scope,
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
    return list_note_problems(vault.index, limit)


@router.get(
    "/properties",
    response_model=list[PropertyKey],
    dependencies=[Depends(refuse_unknown_query)],
)
def list_properties(
    limit: int = Query(100, ge=1, le=500),
    vault: VaultRuntime = Depends(get_vault),
) -> list[PropertyKey]:
    """The frontmatter keys the notes use, each with the number of notes that
    have it, the most used first. A search filters by them: `status:open`,
    `due<2027-01-15`."""
    return list_property_keys(vault.index, limit)


def _read(access: VaultAccess, path: str) -> Note:
    root = access.runtime.config.root
    if in_trash(root, path):
        check_may_read_trash(access)
    try:
        return read_note(root, path)
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class CurrentVersion(BaseModel):
    version: str


# Before the route of the note itself, which would take `…/version` for a path.
@router.get("/notes/{path:path}/version", response_model=CurrentVersion)
def get_note_version(
    path: str, access: VaultAccess = Depends(get_vault_access)
) -> CurrentVersion:
    """The `version` of a note without its text: whether the note changed since
    it was loaded. A vault that logs who reads its notes doesn't log this."""
    return CurrentVersion(version=_read(access, path).version)


@router.get("/notes/{path:path}", response_model=Note)
def get_note(  # pylint: disable=too-many-arguments
    path: str,
    *,
    x_offline_copy: bool = Header(
        False, description="Set by the web app when it keeps every note for offline."
    ),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> Note:
    vault = access.runtime
    note = _read(access, path)
    if x_offline_copy:
        # The app fetches every note, which says nothing of any one of them.
        record_read(
            auth_db, caller, rest_channel(caller), vault, None, {"offline_copy": True}
        )
    else:
        record_read(auth_db, caller, rest_channel(caller), vault, note.path)
    return note


async def _note_text(request: Request) -> str:
    """The body, at most as large as what the proxy lets through: an attachment
    and 1 MiB, so that notes can be saved where files are kept out."""
    most = get_settings().max_attachment_size_bytes + 1024 * 1024
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > most:
            raise HTTPException(status_code=413, detail="The note is too large")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal(400, "The note must be UTF-8 text", "invalid_note") from exc


@router.put(
    "/notes/{path:path}",
    response_model=Note | Proposal,
    responses={200: {"model": Note}, **PROPOSED},
    dependencies=[Depends(require_proposable_vault)],
)
# Each argument is a path, header or dependency FastAPI injects.
async def put_note(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    path: str,
    request: Request,
    response: Response,
    vault: VaultRuntime = Depends(get_vault),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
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
) -> Note | Proposal:
    # Custom headers rather than If-Match/If-None-Match: nginx's
    # not-modified filter evaluates those itself, and on a proxied 200
    # without an ETag it can turn a save that already happened into a 412.
    if x_create_only not in (None, "1"):
        raise HTTPException(status_code=400, detail="X-Create-Only must be 1")
    raw_content = await _note_text(request)
    if not at_least(access.role, "write"):
        response.status_code = 202
        return propose_save(
            auth_db,
            caller,
            vault,
            path,
            raw_content,
            must_not_exist=x_create_only == "1",
            expected_version=x_base_version,
        )
    try:
        with (
            save_conflicts_as_http_errors(),
            rest_change(vault.config.root, caller, "edit"),
        ):
            note, created = write_note_reporting_creation(
                vault.config.root,
                path,
                raw_content,
                must_not_exist=x_create_only == "1",
                expected_version=x_base_version,
            )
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
        # In a thread, as it waits for its turn to write. One of those that answer
        # requests: rescans can fill the ones `run_to_end` uses.
        await run_in_threadpool(
            upsert_note_in_index, vault.index, vault.config.root, path
        )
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
    responses=PROPOSED,
    dependencies=[Depends(require_proposable_vault)],
)
def delete_note_endpoint(
    path: str,
    vault: VaultRuntime = Depends(get_vault),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> Response:
    if not at_least(access.role, "write"):
        proposed = propose_delete(auth_db, caller, vault, path)
        return JSONResponse(proposed.model_dump(mode="json"), status_code=202)
    # Links and the index know a note by one spelling of its path.
    path = posixpath.normpath(path)
    with (
        note_refusals_as_http_errors(),
        rest_change(vault.config.root, caller, "delete"),
    ):
        trashed = discard_note(
            vault.config.root,
            path,
            retention_days=get_settings().cerebrum_trash_retention_days,
        )

    try:
        remove_note_from_index(vault.index, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception(
            "Failed to update index for %s after a successful delete", path
        )
    detail: dict[str, object] | None = {"trash": trashed} if trashed else None
    record_rest_activity(auth_db, caller, vault.config.name, "delete", path, detail)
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
    auth_db: AccountsStore = Depends(get_auth_db),
) -> Note:
    # Links and the index know a note by one spelling of its path.
    path, new_path = posixpath.normpath(path), posixpath.normpath(body.new_path)
    with note_refusals_as_http_errors():
        if restores_to(path, new_path):
            if body.title is not None:
                raise InvalidNotePathError(
                    path, "Restore a deleted note first, then change its title"
                )
            # Read first: a move answers with the note, and refuses one it
            # can't show.
            read_note(vault.config.root, path)
            with rest_change(vault.config.root, caller, "restore"):
                restore_note(vault.config.root, path)
            sync_note_in_index(vault.index, vault.config.root, new_path)
            record_rest_activity(
                auth_db, caller, vault.config.name, "restore", new_path
            )
            record_read(auth_db, caller, rest_channel(caller), vault, new_path)
            return read_note(vault.config.root, new_path)
        with rest_change(vault.config.root, caller, "move"):
            note, retargeted_paths = move_note(
                vault.config.root,
                path,
                new_path,
                title=body.title,
                notes_to_read=notes_to_relink(vault.index),
            )

    move_in_index(vault.index, vault.config.root, (path, new_path), retargeted_paths)
    follow_move(auth_db, vault.config, path, new_path)
    # One entry, whatever number of notes had their links retargeted.
    record_rest_activity(
        auth_db,
        caller,
        vault.config.name,
        "move",
        new_path,
        {"from": path},
    )
    record_read(auth_db, caller, rest_channel(caller), vault, new_path)
    return note
