"""Reading a long list a page at a time. A cursor names the last row a page
held, not a count of rows, so notes added or deleted between two calls never
make the next page skip or repeat one."""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cerebrum.index.db import (
    parse_for,
    replaced_notes,
    row_to_hit,
    row_to_note_meta,
)
from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.notes.models import NoteMeta, SearchHit


class InvalidCursorError(ValueError):
    """The cursor is not one this list gave."""

    def __init__(self) -> None:
        super().__init__(
            "This cursor isn't one this list gave; leave it out to start again "
            "from the beginning"
        )


def encode_cursor(kind: str, *key: str | int) -> str:
    """An opaque cursor for the row `key`, good only for the list `kind`."""
    raw = json.dumps([kind, *key]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(kind: str, cursor: str, *types: type) -> list[str | int]:
    """The key `encode_cursor` put in `cursor`, whose parts must be of
    `types`. Raises `InvalidCursorError` for anything else, another list's
    cursor included."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        parts = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
    except (binascii.Error, ValueError, RecursionError) as exc:
        raise InvalidCursorError from exc
    if (
        not isinstance(parts, list)
        or parts[:1] != [kind]
        or [type(part) for part in parts[1:]] != list(types)
    ):
        raise InvalidCursorError
    try:
        # JSON can hold half a character, which SQLite can't take.
        "".join(str(part) for part in parts).encode()
    except UnicodeEncodeError as exc:
        raise InvalidCursorError from exc
    return parts[1:]


@dataclass(frozen=True)
class NotePage:
    notes: list[NoteMeta]
    # How many notes there are in all, on this page and the others.
    total: int
    # For the next page; None on the last one.
    next_cursor: str | None


# By path, the order of every note list; `path` is unique, so it is a key.
_NOTE_CURSOR = "note"


def _one_more(limit: int | None) -> int:
    """The rows to ask SQLite for: one past the page, or, as -1, all."""
    return -1 if limit is None else limit + 1


def _after(cursor: str | None) -> str:
    """The path the page starts after; "" sorts before every path."""
    if cursor is None:
        return ""
    [path] = decode_cursor(_NOTE_CURSOR, cursor, str)
    return str(path)


def _page(rows: Sequence[Mapping[str, Any]], limit: int | None, total: int) -> NotePage:
    """A page from up to `limit + 1` rows: the extra one says there is more."""
    notes = [row_to_note_meta(row) for row in rows[:limit]]
    more = limit is not None and len(rows) > limit
    cursor = encode_cursor(_NOTE_CURSOR, notes[-1].path) if more else None
    return NotePage(notes, total, cursor)


def list_notes_page(
    index: IndexFile,
    *,
    limit: int | None,
    cursor: str | None = None,
    scope: NoteScope = EVERY_NOTE,
) -> NotePage:
    """The notes in `scope`, by path; without a `limit`, all those after
    `cursor`."""
    where, scoped = scope.where()
    params = {**scoped, "after": _after(cursor), "limit": _one_more(limit)}
    with index.reading() as conn:
        [total] = conn.execute(
            f"SELECT COUNT(*) FROM notes WHERE {where}",  # noqa: S608 -- fixed clauses
            params,
        ).fetchone()
        rows = read_rows(
            conn,
            "SELECT path, title, tags, created, updated FROM notes"
            f" WHERE {where} AND path > :after"  # noqa: S608 -- fixed clauses
            " ORDER BY path LIMIT :limit",
            params,
        )
    return _page(rows, limit, total)


def page_of_paths(
    conn: sqlite3.Connection, paths: set[str], *, limit: int | None, cursor: str | None
) -> NotePage:
    """A page of the notes at `paths`, by path. Read in the
    caller's block, so the notes are the ones it found."""
    after = _after(cursor)
    wanted = sorted(path for path in paths if path > after)
    if limit is not None:
        wanted = wanted[: limit + 1]
    rows = read_rows(
        conn,
        "SELECT path, title, tags, created, updated FROM notes"
        f" WHERE path IN ({','.join('?' * len(wanted))}) ORDER BY path",
        wanted,
    )
    return _page(rows, limit, len(paths))


def filtered_notes_page(  # pylint: disable=too-many-locals
    index: IndexFile,
    query: str,
    *,
    limit: int | None,
    cursor: str | None,
    scope: NoteScope = EVERY_NOTE,
) -> tuple[list[SearchHit], str | None]:
    """The notes a query of only filters lists, by path, with the cursor for
    the next page. Without any it lists none, as `search_notes` does."""
    parsed = parse_for(index, query, scope)
    after = _after(cursor)
    if not parsed.is_listing:
        return [], None
    where, scoped = scope.narrowed(parsed.filters).where()
    with index.reading() as conn:
        rows = read_rows(
            conn,
            "SELECT path, title, tags, created, updated, description"
            f" FROM notes WHERE {where} AND path > :after"  # noqa: S608 -- fixed clauses
            " ORDER BY path",
            {**scoped, "after": after},
        )
    hits: list[SearchHit] = []
    next_cursor = None
    for row in rows:
        if not parsed.matches(json.loads(row["tags"])):
            continue
        if limit is not None and len(hits) == limit:
            next_cursor = encode_cursor(_NOTE_CURSOR, hits[-1].path)
            break
        hits.append(row_to_hit(row))
    replaced = replaced_notes(index, [hit.path for hit in hits])
    for hit in hits:
        hit.superseded_by = replaced.get(hit.path)
    return hits, next_cursor


# The list, its order and cursor kind, and the page: each named at the call.
def page_by_key[Item, Key: tuple[str | int, ...]](  # pylint: disable=too-many-arguments
    items: list[Item],
    key: Callable[[Item], Key],
    *,
    kind: str,
    types: tuple[type, ...],
    limit: int | None,
    cursor: str | None,
) -> tuple[list[Item], str | None]:
    """A page of `items`, already in the order of `key`, whose parts are of
    `types`, with the cursor for the next one."""
    if cursor is not None:
        after = tuple(decode_cursor(kind, cursor, *types))
        items = [item for item in items if key(item) > after]
    if limit is None or len(items) <= limit:
        return items, None
    page = items[:limit]
    return page, encode_cursor(kind, *key(page[-1]))
