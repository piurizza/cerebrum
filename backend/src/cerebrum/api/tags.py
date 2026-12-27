"""Renaming a tag in every note of a vault."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints

from cerebrum.activity import record_activity, rest_change, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    require_writable_vault,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.db import list_notes
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.index.search_query import normalize_tag, tags_match
from cerebrum.notes.tag_rename import clean_tag, rename_tag
from cerebrum.vaults import VaultRuntime

router = APIRouter()

_Tag = Annotated[str, StringConstraints(max_length=1000)]


class RenameTagRequest(BaseModel):
    # With or without `#`; upper and lower case are one. The tags under it, such
    # as `work/acme` under `work`, are renamed with it.
    tag: _Tag
    new_tag: _Tag


class RenamedTag(BaseModel):
    # The new tag as it was written.
    tag: str
    # How many notes were changed.
    changed: int
    # The notes that have the tag and couldn't be changed.
    failed: list[str]


@router.post(
    "/tags/rename",
    response_model=RenamedTag,
    dependencies=[Depends(require_writable_vault)],
)
def rename_tag_route(
    body: RenameTagRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> RenamedTag:
    """Give a tag another name in every note that has it. When the new tag is
    there already, the two become one, which can't be undone by renaming it
    back."""
    try:
        new = clean_tag(body.new_tag)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    old = normalize_tag(body.tag)
    paths = [
        note.path
        for note in list_notes(vault.index)
        if old and any(tags_match(tag, old) for tag in note.tags)
    ]
    if not paths:
        raise HTTPException(status_code=404, detail="No note has this tag")
    changed: list[str] = []
    failed: list[str] = []
    root = vault.config.root
    with rest_change(root, caller, "tag-rename"):
        for path, done in rename_tag(root, paths, old, new):
            (changed if done else failed).append(path)
            sync_note_in_index(vault.index, root, path)
    # One entry, whatever number of notes had the tag.
    record_activity(
        auth_db,
        caller,
        rest_channel(caller),
        vault.config.name,
        "tag-rename",
        detail={"from": old, "to": new, "notes": len(changed)},
    )
    return RenamedTag(tag=new, changed=len(changed), failed=failed)
