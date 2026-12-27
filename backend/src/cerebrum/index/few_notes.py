"""Words, snippets and marks in a few notes of a large vault.

FTS5 goes through every note that has a word, also when it is only asked about ten:
with 100,000 notes that takes longer than ranking them. A copy of just those notes
answers the same questions with the same statements."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager

from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.word_counts import totals

# In a smaller vault, and with more notes or longer ones, a copy takes longer than it
# saves.
FEWEST_NOTES = 10_000
_MOST_NOTES = 60
# In all of them, for each note of the vault: FTS5 takes longer the more there are.
_CHARS_A_NOTE = 5

_THESE = (
    "FROM notes n CROSS JOIN notes_fts f ON f.rowid = n.id"
    " WHERE n.path IN (SELECT value FROM json_each(?))"
)
_TABLES = (
    "CREATE TABLE notes (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE)",
    "CREATE VIRTUAL TABLE notes_fts USING fts5(title, body, tokenize='porter')",
)


@contextmanager
def reading_few(index: IndexFile, paths: Sequence[str]) -> Iterator[sqlite3.Connection]:
    """`index.reading()` for a question about the notes at `paths`: in a large vault
    a connection with only those, in `notes` (`id` and `path`) and `notes_fts`."""
    with index.reading() as conn:
        copy = _copy(conn, paths)
        if copy is None:
            yield conn
            return
    with closing(copy):
        yield copy


def _copy(conn: sqlite3.Connection, paths: Sequence[str]) -> sqlite3.Connection | None:
    notes, _ = totals(conn)
    if notes < FEWEST_NOTES or len(paths) > _MOST_NOTES:
        return None
    wanted = (json.dumps(list(paths)),)
    [chars] = conn.execute(f"SELECT total(length(f.body)) {_THESE}", wanted).fetchone()
    if chars > notes * _CHARS_A_NOTE:
        return None
    rows = read_rows(conn, f"SELECT n.id, n.path, f.title, f.body {_THESE}", wanted)
    copy = sqlite3.connect(":memory:", isolation_level=None)
    copy.row_factory = sqlite3.Row
    for table in _TABLES:
        copy.execute(table)
    copy.execute("BEGIN")
    copy.executemany(
        "INSERT INTO notes VALUES (?, ?)", [(row["id"], row["path"]) for row in rows]
    )
    copy.executemany(
        "INSERT INTO notes_fts (rowid, title, body) VALUES (?, ?, ?)",
        [(row["id"], row["title"], row["body"]) for row in rows],
    )
    copy.execute("COMMIT")
    return copy
