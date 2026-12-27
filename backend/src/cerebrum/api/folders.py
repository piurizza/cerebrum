"""Renaming or moving a folder of notes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints

from cerebrum.activity import record_rest_activity, rest_change
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    require_writable_vault,
)
from cerebrum.api.trash import note_refusals_as_http_errors
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import move_in_index
from cerebrum.index.own_moves import noted_in
from cerebrum.index.relinking import notes_to_relink
from cerebrum.notes.folder_move import (
    FolderExistsError,
    FolderNotFoundError,
    NoteInTheWayError,
    check_folder_move,
    clean_folder,
    move_folder,
    moved_path,
)
from cerebrum.proposals import follow_move
from cerebrum.vaults import VaultRuntime

router = APIRouter()

_Folder = Annotated[str, StringConstraints(max_length=4096)]


class MoveFolderRequest(BaseModel):
    folder: _Folder
    # Where it goes, its own name included. Nothing may be there yet.
    new_folder: _Folder
    # A folder may be there, that takes the notes beside its own. A move that
    # was cut short is finished like this.
    into_existing: bool = False


class MovedFolder(BaseModel):
    folder: str
    # How many notes moved.
    moved: int
    # The notes that stayed, such as one whose front matter can't be read.
    failed: list[str]


def _move_each(
    vault: VaultRuntime,
    auth_db: AccountsStore,
    caller: Caller,
    move: tuple[str, str],
    notes: list[str],
) -> tuple[int, list[str]]:
    """How many notes moved, and the ones that stayed."""
    root = vault.config.root
    moved = 0
    failed: list[str] = []
    steps = move_folder(
        root, move, notes, notes_to_relink(vault.index), noted_in(vault.index)
    )
    while True:
        # Each on its own, or the history can't tell which note became which.
        with rest_change(root, caller, "move"):
            path, relinked = next(steps, (None, None))
        if path is None:
            break
        if relinked is None:
            failed.append(path)
            continue
        moved += 1
        new_path = moved_path(path, *move)
        move_in_index(vault.index, root, (path, new_path), relinked)
        follow_move(auth_db, vault.config, path, new_path)
    return moved, failed


@router.post(
    "/folders/move",
    response_model=MovedFolder,
    dependencies=[Depends(require_writable_vault)],
)
def move_folder_route(
    body: MoveFolderRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> MovedFolder:
    """Move a folder with everything in it, folders in it included. Links
    follow, as in a move of a single note."""
    root = vault.config.root
    folder, new_folder = (
        clean_folder(body.folder),
        clean_folder(body.new_folder.strip()),
    )
    with note_refusals_as_http_errors():
        try:
            notes = check_folder_move(
                root, folder, new_folder, into_existing=body.into_existing
            )
        except FolderNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail="No folder with notes is there"
            ) from exc
        except FolderExistsError as exc:
            raise HTTPException(
                status_code=409, detail=f"{new_folder} is there already"
            ) from exc
        except NoteInTheWayError as exc:
            raise HTTPException(
                status_code=409, detail=f"{exc} is there already"
            ) from exc
    moved, failed = _move_each(vault, auth_db, caller, (folder, new_folder), notes)
    detail: dict[str, object] = {"from": folder, "notes": moved}
    record_rest_activity(
        auth_db, caller, vault.config.name, "folder-move", new_folder, detail
    )
    return MovedFolder(folder=new_folder, moved=moved, failed=failed)
