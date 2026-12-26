"""A board of notes: a saved search, with a column for each status."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault_access,
    refuse_unknown_query,
)
from cerebrum.api.trash import check_may_read_trash, note_refusals_as_http_errors
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.index.board import BoardColumn, board_query, read_board
from cerebrum.index.db import search_notes
from cerebrum.index.scope import NoteScope
from cerebrum.index.search_query import property_key, property_text
from cerebrum.notes.parser import parse_note
from cerebrum.notes.service import read_note
from cerebrum.notes.trash import in_trash
from cerebrum.vaults import VaultAccess, VaultRuntime

router = APIRouter()


def _as_shown(value: object) -> object:
    """`yes`, a day and a number in `columns` are the text a card has."""
    if isinstance(value, bool):
        return str(value).lower()
    return value.isoformat() if isinstance(value, date) else value


_Column = Annotated[
    str,
    BeforeValidator(_as_shown),
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]
# Every save sets the dates, and a note has many tags.
_NOT_SETTABLE = {"created", "updated", "tags"}


class _BoardNote(BaseModel):
    """What the frontmatter of a `type: board` note says about the board."""

    model_config = ConfigDict(coerce_numbers_to_str=True)

    query: Annotated[str, Field(min_length=1, max_length=500)] = "type:task"
    group_by: Annotated[str, Field(pattern=r"^[^\W_]([\w .-]{0,98}\w)?$")] = "status"
    columns: Annotated[list[_Column], Field(max_length=50)] | None = None


class BoardName(BaseModel):
    path: str
    title: str


class Board(BaseModel):
    # The note that describes the board, null for the one every vault has.
    path: str | None
    title: str
    query: str
    # The property that says which column a note is in.
    group_by: str
    columns: list[BoardColumn]
    # Other values that have no column, as there are too many.
    hidden_columns: int
    # What a note needs, besides its column, for `query` to find it.
    card_properties: dict[str, str]
    card_tags: list[str]
    # The caller's username, to put in `assignee`.
    you: str
    # The vault's other boards: its notes with `type: board`.
    boards: list[BoardName]


@router.get(
    "/board", response_model=Board, dependencies=[Depends(refuse_unknown_query)]
)
def get_board(
    path: str | None = Query(None, description="A note with `type: board`."),
    limit: int = Query(100, ge=1, le=500, description="The most cards in a column."),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Board:
    """The notes with `type: task` in a column for each `status`, or the board a
    note describes with `query`, `group_by` and `columns`. Move a card with
    `PATCH /notes/{path}/properties` and the card's `version`."""
    vault = access.runtime
    title, board = "Board", _BoardNote()
    if path is not None:
        if in_trash(vault.config.root, path):
            check_may_read_trash(access)
        title, board = _described(vault, path)
    columns = board.columns
    if columns is None:
        by_status = property_key(board.group_by) == "status"
        columns = ["todo", "doing", "done"] if by_status else []
    parsed = board_query(board.query)
    found = search_notes(
        vault.conn, "type:board", scope=NoteScope(keys=frozenset({"type"}))
    )
    skipped = f"{vault.config.templates_folder.strip('/')}/"
    shown, hidden = read_board(
        vault.conn,
        vault.config.root,
        board.query,
        board.group_by,
        columns,
        skipped_folder=vault.config.templates_folder,
        limit=limit,
    )
    return Board(
        path=path,
        title=title,
        query=board.query,
        group_by=board.group_by,
        columns=shown,
        hidden_columns=hidden,
        card_properties={
            wanted.key: wanted.value
            for wanted in parsed.filters
            if wanted.operator == ":" and wanted.value != "*" and not wanted.excluded
        },
        card_tags=list(parsed.include),
        you=_username(auth_db, caller),
        boards=[
            BoardName(path=hit.path, title=hit.title)
            for hit in found
            if skipped == "/" or not hit.path.startswith(skipped)
        ],
    )


def _username(auth_db: sqlite3.Connection, caller: Caller) -> str:
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT username FROM users WHERE id = ?", (caller.user_id,)
        ).fetchone()
    return str(row["username"])


def _described(vault: VaultRuntime, path: str) -> tuple[str, _BoardNote]:
    with note_refusals_as_http_errors():
        note = read_note(vault.config.root, path)
        written = parse_note(path, note.content).metadata
    # As a search reads them: `Type: Board` is one too.
    metadata = {property_key(str(key)): value for key, value in written.items()}
    if property_text(str(metadata.get("type"))) != "board":
        raise HTTPException(
            status_code=422, detail=f"{path} is no board: it has no `type: board`"
        )
    try:
        board = _BoardNote.model_validate(metadata)
    except ValidationError as exc:
        wrong = exc.errors()[0]
        raise HTTPException(
            status_code=422,
            detail=f"The board's `{wrong['loc'][0]}` can't be used: {wrong['msg']}",
        ) from exc
    if property_key(board.group_by) in _NOT_SETTABLE:
        raise HTTPException(
            status_code=422,
            detail="A board can't group by tags or by a date every save sets",
        )
    return note.title or PurePosixPath(path).stem, board
