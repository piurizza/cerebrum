from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from cerebrum.accounts.vault_access import at_least
from cerebrum.activity import record_rest_activity, rest_change
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault_access,
    refuse_unknown_query,
    require_writable_vault,
)
from cerebrum.api.errors import Refusal
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.notes.models import TrashedNotes
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
)
from cerebrum.notes.trash import list_trash, purge_note, restore_note
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultAccess

router = APIRouter()

TRASH_NEEDS_WRITE = "Reading deleted notes needs write access to the vault"


class RestoreRequest(BaseModel):
    # The note's path in the trash, as the list gives it.
    path: str


class RestoredNote(BaseModel):
    path: str


def check_may_read_trash(access: VaultAccess) -> None:
    """403 for an account that may only read or propose: it should not go on
    reading what was deleted. The same level as a restore takes."""
    if not at_least(access.role, "write"):
        raise Refusal(403, TRASH_NEEDS_WRITE, "more_access_needed")


@router.get(
    "/trash",
    response_model=TrashedNotes,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_trash_endpoint(
    limit: int = Query(100, ge=1, le=500),
    access: VaultAccess = Depends(get_vault_access),
) -> TrashedNotes:
    """The deleted notes that can still be restored, the last deleted
    first. Needs write access."""
    check_may_read_trash(access)
    return list_trash(
        access.runtime.config.root,
        limit,
        retention_days=get_settings().cerebrum_trash_retention_days,
    )


@router.post(
    "/trash/restore",
    response_model=RestoredNote,
    dependencies=[Depends(require_writable_vault)],
)
def restore_endpoint(
    body: RestoreRequest,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> RestoredNote:
    """Puts a deleted note back where it was, with its attachments. 409 when
    another note has that path now."""
    vault = access.runtime
    with (
        note_refusals_as_http_errors(),
        rest_change(vault.config.root, caller, "restore"),
    ):
        restored = restore_note(vault.config.root, body.path)
    sync_note_in_index(vault.index, vault.config.root, restored)
    record_rest_activity(auth_db, caller, vault.config.name, "restore", restored)
    return RestoredNote(path=restored)


@router.delete(
    "/trash/{path:path}",
    status_code=204,
    dependencies=[Depends(require_writable_vault)],
)
def purge_endpoint(
    path: str,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> Response:
    """Deletes one note in the trash for good, now. `path` is its path as the
    list gives it."""
    vault = access.runtime
    with note_refusals_as_http_errors():
        purge_note(vault.config.root, path)
    record_rest_activity(auth_db, caller, vault.config.name, "purge", path)
    return Response(status_code=204)


@contextmanager
def save_conflicts_as_http_errors() -> Iterator[None]:
    """The note is not as the caller of a save last saw it."""
    try:
        yield
    except NoteAlreadyExistsError as exc:
        raise HTTPException(
            status_code=412, detail=f"A note already exists at {exc}"
        ) from exc
    except NoteVersionConflictError as exc:
        raise HTTPException(
            status_code=412, detail="The note changed since it was loaded"
        ) from exc


@contextmanager
def note_refusals_as_http_errors() -> Iterator[None]:
    """The refusals of a move, a delete, a restore or a purge."""
    try:
        yield
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except NoteAlreadyExistsError as exc:
        taken = f"A note already exists at {exc}"
        raise HTTPException(status_code=409, detail=taken) from exc
    except InvalidNotePathError as exc:
        reason = exc.reason or "Invalid note path"
        raise HTTPException(status_code=400, detail=reason) from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
