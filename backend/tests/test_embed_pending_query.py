"""The embedding worker's query for the notes that still need a vector
(`search/worker.py`): which notes it lists, in which order, and that it is
driven from `notes` rather than a scan of the search table."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from cerebrum.index.indexer import rebuild_index
from cerebrum.notes.service import write_note
from cerebrum.search.worker import _PENDING  # pylint: disable=protected-access

NAME = "demo/model"
CURRENT = f"{NAME}/4"


def _params(*, width_unknown: bool = False, limit: int = 16) -> dict[str, object]:
    return {
        "chars": 2000,
        "current": NAME if width_unknown else CURRENT,
        "name": NAME,
        "width_unknown": int(width_unknown),
        "limit": limit,
    }


def _pending(db: sqlite3.Connection, **kwargs: bool | int) -> list[sqlite3.Row]:
    return db.execute(_PENDING, _params(**kwargs)).fetchall()  # type: ignore[arg-type]


def _hash_of(db: sqlite3.Connection, path: str) -> str:
    return str(
        db.execute("SELECT content_hash FROM notes WHERE path = ?", (path,)).fetchone()[
            0
        ]
    )


def _index(vault: Path, db: sqlite3.Connection, names: list[str]) -> None:
    for number, name in enumerate(names):
        write_note(vault, f"{name}.md", f"body of {name}")
        os.utime(vault / f"{name}.md", (1_000 + number, 1_000 + number))
    rebuild_index(db, vault)


def test_it_lists_only_the_notes_that_need_a_vector_newest_first(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(vault, db, ["new", "stale", "other-model", "current", "failed", "wide"])
    with db:
        db.executemany(
            "INSERT INTO note_vectors (path, content_hash, model, vector) "
            "VALUES (?, ?, ?, NULL)",
            [
                ("stale.md", "an older hash", CURRENT),
                ("other-model.md", _hash_of(db, "other-model.md"), "another/4"),
                ("current.md", _hash_of(db, "current.md"), CURRENT),
                # A failure marker under the note's hash is not retried.
                ("failed.md", _hash_of(db, "failed.md"), NAME),
                ("wide.md", _hash_of(db, "wide.md"), CURRENT),
            ],
        )

    rows = _pending(db)

    assert [row["path"] for row in rows] == ["other-model.md", "stale.md", "new.md"]
    assert [row["body"] for row in rows] == [
        "body of other-model",
        "body of stale",
        "body of new",
    ]


def test_a_stored_name_and_width_is_current_until_the_width_is_known(
    vault: Path, db: sqlite3.Connection
) -> None:
    _index(vault, db, ["a"])
    with db:
        db.execute(
            "INSERT INTO note_vectors (path, content_hash, model) VALUES (?, ?, ?)",
            ("a.md", _hash_of(db, "a.md"), CURRENT),
        )

    assert not _pending(db, width_unknown=True)
    assert not _pending(db)
    with db:
        db.execute("UPDATE note_vectors SET model = ?", (f"{NAME}/8",))
    assert not _pending(db, width_unknown=True)
    assert [row["path"] for row in _pending(db)] == ["a.md"]


def test_it_stops_at_the_limit(vault: Path, db: sqlite3.Connection) -> None:
    _index(vault, db, [f"n{number:02}" for number in range(10)])

    rows = _pending(db, limit=3)

    assert [row["path"] for row in rows] == ["n09.md", "n08.md", "n07.md"]


def test_the_body_is_cut_to_what_the_model_reads(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "long.md", "word " * 1000)
    rebuild_index(db, vault)

    (row,) = _pending(db)

    assert len(row["body"]) == 2000


def test_it_is_driven_from_the_notes_by_modification_time(
    db: sqlite3.Connection,
) -> None:
    """Left alone the planner scans the whole search table, bodies and all,
    on every pass of the worker."""
    plan = [
        row[3]
        for row in db.execute(f"EXPLAIN QUERY PLAN {_PENDING}", _params())  # type: ignore[arg-type]
    ]

    assert plan[0] == "SCAN n USING INDEX idx_notes_mtime"
