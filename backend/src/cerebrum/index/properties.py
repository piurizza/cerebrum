"""The frontmatter of every note as rows (`properties` in schema.sql), which
`status:open` and `due<2027-01-15` in a search filter by."""

from __future__ import annotations

import sqlite3
from collections import deque
from collections.abc import Iterator
from datetime import date, datetime
from typing import NamedTuple

from pydantic import BaseModel

from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.search_query import (
    as_day,
    as_number,
    property_key,
    property_text,
)

# YAML can refer to one list many times over, so a few lines may stand for
# millions of values, or hold themselves.
_MOST_VALUES = 500
_DEEPEST = 8
# A longer text is no state, name or date. The note still has the key.
_LONGEST_TEXT = 200


class Property(NamedTuple):
    """A value in the forms it can be compared in."""

    key: str
    text: str | None
    number: float | None
    day: str | None
    # As the note has it, to show; a long one is cut.
    written: str


class PropertyKey(BaseModel):
    key: str
    # How many notes have it.
    notes: int


def properties_of(metadata: dict[str, object]) -> list[Property]:
    """Every value in `metadata`, each once: a list gives one for each item,
    and a key inside another is `outer.inner`. An empty value gives none, so
    `-assignee:*` finds the notes where it is still to be filled in."""
    found: dict[Property, None] = {}
    for key, value in _values(metadata):
        text = property_text(value)
        short = len(text) <= _LONGEST_TEXT
        if text:
            row = Property(
                key,
                text if short else None,
                as_number(text),
                as_day(value.strip()),
                _shown(value),
            )
            found[row] = None
    return list(found)


def _values(metadata: dict[str, object]) -> Iterator[tuple[str, str]]:
    """The key and text of each value, in the order of the file."""
    # First in, first out: a long list hides none of the keys after it.
    waiting: deque[tuple[str, object, int]] = deque([("", metadata, 0)])
    for _ in range(_MOST_VALUES):
        if not waiting:
            return
        key, value, depth = waiting.popleft()
        inside: list[tuple[str, object]] = []
        if isinstance(value, dict):
            prefix = f"{key}." if key else ""
            for name, item in list(value.items())[:_MOST_VALUES]:
                inside.append((prefix + property_key(str(name)), item))
        elif isinstance(value, (list, tuple, set)):
            inside = [(key, item) for item in list(value)[:_MOST_VALUES]]
        elif isinstance(value, bool):
            yield key, str(value).lower()
        elif isinstance(value, (datetime, date)):
            yield key, value.isoformat()
        elif isinstance(value, (str, int, float)):
            yield key, _written(value)
        if depth < _DEEPEST:
            waiting += [(name, item, depth + 1) for name, item in inside]


def _shown(value: str) -> str:
    line = " ".join(value.split())
    return line if len(line) <= _LONGEST_TEXT else f"{line[:_LONGEST_TEXT]}…"


def _written(value: str | int | float) -> str:
    try:
        return str(value)
    except ValueError:
        # A number of thousands of digits, which Python doesn't write out.
        return "9" * (_LONGEST_TEXT + 1)


def write_properties(
    conn: sqlite3.Connection, path: str, metadata: dict[str, object]
) -> None:
    """The rows of one note, in place of those it had. The caller is in
    a `writing` block."""
    conn.execute("DELETE FROM properties WHERE source_path = ?", (path,))
    conn.executemany(
        "INSERT INTO properties (source_path, key, text, number, day, written)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(path, *item) for item in properties_of(metadata)],
    )


def list_property_keys(index: IndexFile, limit: int) -> list[PropertyKey]:
    """The keys the notes use, the most used first."""
    with index.reading() as conn:
        rows = read_rows(
            conn,
            "SELECT key, COUNT(DISTINCT source_path) AS notes FROM properties"
            " GROUP BY key ORDER BY notes DESC, key LIMIT ?",
            (limit,),
        )
    return [PropertyKey(key=row["key"], notes=row["notes"]) for row in rows]
