"""Notes as cards on a board, in a column for each value of one property."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from cerebrum.index.db import search_notes
from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.indexer import hash_content
from cerebrum.index.scope import NoteScope
from cerebrum.index.search_query import (
    ParsedQuery,
    parse_query,
    property_key,
    property_text,
)
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import (
    InvalidNotePathError,
    decode_note,
    note_version,
    resolve_note_path,
)

# What a card shows besides its title.
_SHOWN = ("assignee", "due", "priority", "blocked_by")


class BoardCard(BaseModel):
    path: str
    title: str
    # To change a property with, so a card someone else moved since is refused.
    # Empty when the file has changed since it was indexed, or can't be read.
    version: str
    assignee: str | None
    due: str | None
    priority: str | None
    blocked_by: list[str]
    # Whether the column's property has one value at most: a move replaces it.
    can_move: bool


# The most columns for values nobody asked for, such as one for each title.
_MOST_OTHERS = 50


@dataclass
class _Read:
    """What the index has of a note: the values of the properties asked for, as
    written and in order, and the hash of the text they are from."""

    content_hash: str
    values: dict[str, list[str]] = field(default_factory=dict)

    def first(self, key: str) -> str | None:
        return self.values.get(key, [None])[0]


class BoardColumn(BaseModel):
    # What the property is set to for a card dropped here; null takes it out.
    value: str | None
    # `cards` holds at most the number asked for; `total` counts all.
    total: int
    cards: list[BoardCard]


def read_board(  # pylint: disable=too-many-arguments
    index: IndexFile,
    vault_root: Path,
    query: str,
    group_by: str,
    columns: list[str],
    *,
    skipped_folder: str,
    limit: int,
) -> tuple[list[BoardColumn], int]:
    """The notes `query` finds, those with every word of it, in a column for
    each value of `group_by`: first the notes without one, if there are any,
    then `columns`, then the other values in use. In a column the earliest
    `due` is first. Notes in `skipped_folder` are left out. Also how many other
    values got no column, as there were too many."""
    titles = _matching(index, query, skipped_folder)
    group_key = property_key(group_by)
    notes = _read(index, list(titles), {group_key, *_SHOWN})

    def order(path: str) -> tuple[str, str, str]:
        return notes[path].first("due") or "~", titles[path].lower(), path

    members, others = _grouped(notes, sorted(notes, key=order), group_key)
    shown, hidden = _in_order(columns, others)
    return [
        BoardColumn(
            value=value,
            total=len(paths),
            cards=[
                _card(vault_root, path, titles[path], notes[path], group_key)
                for path in paths[:limit]
            ],
        )
        for value in shown
        for paths in [members.get(property_text(value or ""), [])]
    ], hidden


def _grouped(
    notes: dict[str, _Read], paths: list[str], group_key: str
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The paths of each column by its text as compared, and as first written."""
    members: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for path in paths:
        written = notes[path].first(group_key) or ""
        members.setdefault(property_text(written), []).append(path)
        names.setdefault(property_text(written), written)
    return members, names


def _matching(index: IndexFile, query: str, skipped_folder: str) -> dict[str, str]:
    """The title of each note on the board, by path."""
    scope = NoteScope(keys=frozenset(item.key for item in board_query(query).filters))
    skipped = f"{skipped_folder.strip('/')}/"
    return {
        hit.path: hit.title
        for hit in search_notes(index, query, match_all=True, scope=scope)
        if skipped == "/" or not hit.path.startswith(skipped)
    }


def _in_order(
    columns: list[str], in_use: dict[str, str]
) -> tuple[list[str | None], int]:
    # A column named twice is one.
    listed = {property_text(name): name for name in columns}
    none: list[str | None] = [None] if "" in in_use else []
    others = [in_use[text] for text in sorted(in_use) if text and text not in listed]
    shown = others[:_MOST_OTHERS]
    return [*none, *listed.values(), *shown], len(others) - len(shown)


def board_query(query: str) -> ParsedQuery:
    """`key:value` is a filter here also when no note has the key yet: a new
    board is empty, not a search for the words."""
    return parse_query(query, lambda key: True)


def _read(index: IndexFile, paths: list[str], keys: set[str]) -> dict[str, _Read]:
    """`keys` of each of `paths` that is still there. Under one lock with the
    hashes: a save in between would give a card the old values with the new
    version, and two people could both take one task."""
    wanted = json.dumps(paths)
    with index.reading() as conn:
        hashes = read_rows(
            conn,
            "SELECT path, content_hash FROM notes"
            " WHERE path IN (SELECT value FROM json_each(?))",
            (wanted,),
        )
        rows = read_rows(
            conn,
            "SELECT source_path, key, written FROM properties"
            " WHERE source_path IN (SELECT value FROM json_each(?))"
            " AND key IN (SELECT value FROM json_each(?)) ORDER BY rowid",
            (wanted, json.dumps(sorted(keys))),
        )
    found = {row["path"]: _Read(row["content_hash"]) for row in hashes}
    for row in rows:
        if row["source_path"] in found:
            values = found[row["source_path"]].values
            values.setdefault(row["key"], []).append(row["written"])
    return found


def _card(
    vault_root: Path, path: str, title: str, note: _Read, group_key: str
) -> BoardCard:
    return BoardCard(
        path=path,
        title=title,
        version=_indexed_version(vault_root, path, note.content_hash),
        assignee=note.first("assignee"),
        due=note.first("due"),
        priority=note.first("priority"),
        blocked_by=note.values.get("blocked_by", []),
        can_move=len(note.values.get(group_key, [])) < 2,
    )


def _indexed_version(vault_root: Path, path: str, content_hash: str) -> str:
    """The version of the file the card was made from. That of a newer file
    would let a move overwrite a change the board doesn't show."""
    try:
        raw = resolve_note_path(vault_root, path).read_bytes()
        indexed = hash_content(decode_note(raw)) == content_hash
    except (OSError, InvalidNotePathError, InvalidNoteContentError):
        return ""
    return note_version(raw) if indexed else ""
