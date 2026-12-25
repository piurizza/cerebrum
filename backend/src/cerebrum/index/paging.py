"""Reading a long list a page at a time. A cursor names the last row a page
held, not a count of rows, so notes added or deleted between two calls never
make the next page skip or repeat one."""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from cerebrum.index.db import row_to_hit, row_to_note_meta, write_lock
from cerebrum.index.search_query import parse_query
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


def _page(rows: Sequence[sqlite3.Row], limit: int | None, total: int) -> NotePage:
    """A page from up to `limit + 1` rows: the extra one says there is more."""
    notes = [row_to_note_meta(row) for row in rows[:limit]]
    more = limit is not None and len(rows) > limit
    cursor = encode_cursor(_NOTE_CURSOR, notes[-1].path) if more else None
    return NotePage(notes, total, cursor)


def list_notes_page(
    conn: sqlite3.Connection,
    *,
    limit: int | None,
    cursor: str | None = None,
    folder: str = "",
    changed_since: datetime | None = None,
) -> NotePage:
    """The notes of `folder` (all of them without one), subfolders included,
    by path; without a `limit`, all those after `cursor`. `changed_since`
    keeps those whose file is dated then or later; a time without an offset
    counts as UTC. A note whose last indexing failed is stored with a
    negative date and always kept, since what is known of it is old."""
    after = _after(cursor)
    clauses = ["1"]
    params: dict[str, object] = {"after": after, "limit": _one_more(limit)}
    folder = folder.strip().strip("/")
    if folder:
        # A range on the path's own index: `0` is the character after `/`.
        clauses.append("path > :low AND path < :high")
        params |= {"low": f"{folder}/", "high": f"{folder}0"}
    if changed_since is not None:
        if changed_since.tzinfo is None:
            changed_since = changed_since.replace(tzinfo=UTC)
        clauses.append("(mtime >= :since OR mtime < 0)")
        params["since"] = changed_since.timestamp()
    where = " AND ".join(clauses)
    with write_lock:
        [total] = conn.execute(
            f"SELECT COUNT(*) FROM notes WHERE {where}",  # noqa: S608 -- fixed clauses
            params,
        ).fetchone()
        rows = conn.execute(
            "SELECT path, title, tags, created, updated FROM notes"
            f" WHERE {where} AND path > :after"  # noqa: S608 -- fixed clauses
            " ORDER BY path LIMIT :limit",
            params,
        ).fetchall()
    return _page(rows, limit, total)


def page_of_paths(
    conn: sqlite3.Connection, paths: set[str], *, limit: int | None, cursor: str | None
) -> NotePage:
    """A page of the notes at `paths`, by path. The caller holds
    `write_lock`, so the notes are the ones it found."""
    after = _after(cursor)
    wanted = sorted(path for path in paths if path > after)
    if limit is not None:
        wanted = wanted[: limit + 1]
    rows = conn.execute(
        "SELECT path, title, tags, created, updated FROM notes"
        f" WHERE path IN ({','.join('?' * len(wanted))}) ORDER BY path",
        wanted,
    ).fetchall()
    return _page(rows, limit, len(paths))


def tagged_notes_page(
    conn: sqlite3.Connection, query: str, *, limit: int | None, cursor: str | None
) -> tuple[list[SearchHit], str | None]:
    """The notes a query of only tags lists, by path, with the cursor for
    the next page. Without tags it lists none, as `search_notes` does."""
    parsed = parse_query(query)
    after = _after(cursor)
    if not parsed.has_tags:
        return [], None
    with write_lock:
        rows = conn.execute(
            "SELECT path, title, tags, created, updated, description"
            " FROM notes WHERE path > ? ORDER BY path",
            (after,),
        ).fetchall()
    hits: list[SearchHit] = []
    for row in rows:
        if not parsed.matches(json.loads(row["tags"])):
            continue
        if limit is not None and len(hits) == limit:
            return hits, encode_cursor(_NOTE_CURSOR, hits[-1].path)
        hits.append(row_to_hit(row))
    return hits, None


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
