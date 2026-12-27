"""The files that need repair (`note_problems` in schema.sql): a note whose
frontmatter or text can't be read as it should. The indexer fills the table;
the API and Settings show it."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime

from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.notes.models import NoteProblem, NoteProblems

logger = logging.getLogger(__name__)

# An error can quote the file; more than this says nothing new.
_MAX_ERROR_LENGTH = 500


def record_problem(conn: sqlite3.Connection, path: str, error: str) -> None:
    """Notes that `path` needs repair, and logs it when that is news. The
    caller is in a `writing` block."""
    error = error[:_MAX_ERROR_LENGTH]
    known = conn.execute(
        "SELECT error FROM note_problems WHERE path = ?", (path,)
    ).fetchone()
    if known is None or known[0] != error:
        logger.warning("Note %s needs repair: %s", path, error)
    conn.execute(
        "INSERT INTO note_problems (path, error, first_seen) VALUES (?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET error = excluded.error",
        (path, error, datetime.now(UTC).isoformat()),
    )


def count_note_problems(index: IndexFile) -> int:
    with index.reading() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM note_problems").fetchone()[0])


def list_note_problems(index: IndexFile, limit: int) -> NoteProblems:
    """The files that need repair, by path, at most `limit` of them."""
    with index.reading() as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM note_problems").fetchone()[0])
        rows = read_rows(
            conn,
            "SELECT path, error, first_seen FROM note_problems ORDER BY path LIMIT ?",
            (limit,),
        )
    return NoteProblems(
        total=total,
        notes=[
            NoteProblem(
                path=row["path"],
                error=row["error"],
                first_seen=datetime.fromisoformat(row["first_seen"]),
            )
            for row in rows
        ],
    )
