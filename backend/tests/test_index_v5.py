"""Index version 5: search rows share the note's rowid, a rescan commits in
batches, and the vector table exists (U2, KTD8)."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from cerebrum.index import indexer
from cerebrum.index.db import list_notes, search_notes
from cerebrum.index.indexer import rebuild_index, remove_note, upsert_note
from cerebrum.notes.service import write_note


def _write_notes(vault: Path, count: int) -> None:
    for number in range(count):
        write_note(vault, f"n{number}.md", f"word{number} shared body text")


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _rowids_match(db: sqlite3.Connection) -> bool:
    """Every note has exactly one search row, and that row has the note's
    rowid."""
    notes = {row[0]: row[1] for row in db.execute("SELECT rowid, path FROM notes")}
    fts = [(row[0], row[1]) for row in db.execute("SELECT rowid, path FROM notes_fts")]
    return sorted(fts) == sorted(notes.items())


def _make_version_4(db: sqlite3.Connection) -> None:
    """The index the way 0.7.1 left it: version 4, search rows keyed by
    path, their rowids unrelated to the notes'."""
    with db:
        rows = db.execute(
            "SELECT notes_fts.path, title, body FROM notes_fts"
        ).fetchall()
        db.execute("DELETE FROM notes_fts")
        for offset, row in enumerate(rows):
            db.execute(
                "INSERT INTO notes_fts (rowid, path, title, body) VALUES (?, ?, ?, ?)",
                (1000 + offset, row[0], row[1], row[2]),
            )
    db.execute("PRAGMA user_version = 4")


def _count_parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real_parse = indexer.parse_note

    def counting(path: str, raw: str) -> Any:
        calls.append(path)
        return real_parse(path, raw)

    monkeypatch.setattr(indexer, "parse_note", counting)
    return calls


def test_a_version_4_index_is_rescanned_once_to_version_5(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers AE6."""
    _write_notes(vault, 5)
    rebuild_index(db, vault)
    _make_version_4(db)

    rebuild_index(db, vault)

    assert _version(db) == 5
    assert _rowids_match(db)
    for number in range(5):
        assert [hit.path for hit in search_notes(db, f"word{number}")] == [
            f"n{number}.md"
        ]

    parses = _count_parses(monkeypatch)
    rebuild_index(db, vault)
    assert not parses


def test_a_note_saved_twice_keeps_one_search_row_with_its_rowid(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "other.md", "unrelated")
    upsert_note(db, vault, "other.md")
    write_note(vault, "a.md", "first version")
    upsert_note(db, vault, "a.md")
    write_note(vault, "a.md", "second version")
    upsert_note(db, vault, "a.md")

    rowid = db.execute("SELECT rowid FROM notes WHERE path = 'a.md'").fetchone()[0]
    rows = db.execute("SELECT rowid FROM notes_fts WHERE path = 'a.md'").fetchall()
    assert [row[0] for row in rows] == [rowid]
    assert _rowids_match(db)
    assert [hit.path for hit in search_notes(db, "second")] == ["a.md"]
    assert not search_notes(db, "first")


def test_a_save_does_not_scan_the_search_table_by_path(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "a.md", "content")
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        upsert_note(db, vault, "a.md")
        remove_note(db, "a.md")
    finally:
        db.set_trace_callback(None)

    fts_writes = [s for s in statements if "notes_fts" in s]
    assert fts_writes
    assert not [s for s in fts_writes if "WHERE path" in s]


def test_deleting_a_note_removes_its_search_row_and_vector(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "a.md", "doomed words")
    write_note(vault, "b.md", "kept words")
    upsert_note(db, vault, "a.md")
    upsert_note(db, vault, "b.md")
    with db:
        db.executemany(
            "INSERT INTO note_vectors (path, content_hash, model, vector) "
            "VALUES (?, 'h', 'm', ?)",
            [("a.md", b"\x00" * 8), ("b.md", None)],
        )

    remove_note(db, "a.md")

    assert [row[0] for row in db.execute("SELECT path FROM notes_fts")] == ["b.md"]
    assert [row[0] for row in db.execute("SELECT path FROM note_vectors")] == ["b.md"]


def test_a_note_leaving_the_vault_loses_its_vector_on_rescan(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "a.md", "doomed")
    rebuild_index(db, vault)
    with db:
        db.execute(
            "INSERT INTO note_vectors (path, content_hash, model) "
            "VALUES ('a.md', 'h', 'm')"
        )
    (vault / "a.md").unlink()

    rebuild_index(db, vault)

    assert db.execute("SELECT COUNT(*) FROM note_vectors").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0] == 0


def test_a_stopped_backfill_leaves_a_valid_index_at_the_old_version(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_notes(vault, 450)
    rebuild_index(db, vault)
    _make_version_4(db)
    stop = threading.Event()
    real_parse = indexer.parse_note
    parsed: list[str] = []

    def stop_midway(path: str, raw: str) -> Any:
        parsed.append(path)
        if len(parsed) == 250:
            stop.set()
        return real_parse(path, raw)

    monkeypatch.setattr(indexer, "parse_note", stop_midway)
    rebuild_index(db, vault, stop=stop)

    assert _version(db) == 4
    assert len(parsed) < 450
    db.execute("INSERT INTO notes_fts (notes_fts) VALUES ('integrity-check')")
    # Every search row left belongs to its note by rowid.
    orphans = db.execute(
        "SELECT COUNT(*) FROM notes_fts f LEFT JOIN notes n ON n.rowid = f.rowid "
        "WHERE n.path IS NOT f.path"
    ).fetchone()[0]
    assert orphans == 0
    assert len(list_notes(db)) == 450

    monkeypatch.setattr(indexer, "parse_note", real_parse)
    rebuild_index(db, vault)
    assert _version(db) == 5
    assert _rowids_match(db)


def test_a_rescan_commits_in_batches(vault: Path, db: sqlite3.Connection) -> None:
    _write_notes(vault, 450)
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        rebuild_index(db, vault)
    finally:
        db.set_trace_callback(None)

    commits = [s for s in statements if s.strip().upper().startswith("COMMIT")]
    assert 2 <= len(commits) <= 6
    assert _rowids_match(db)


def test_a_note_saved_by_another_thread_mid_rescan_is_not_lost(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save landing while a backfill scans -- after the scan read the
    note, before its batch is written -- keeps the saved content, and a
    note created mid-scan keeps its row (the fresh-row guard)."""
    _write_notes(vault, 30)
    rebuild_index(db, vault)
    _make_version_4(db)
    real_parse = indexer.parse_note
    parsed: list[str] = []
    saved: list[str] = []

    def save_from_another_thread() -> None:
        target = parsed[0]
        write_note(vault, target, "freshly saved prose")
        upsert_note(db, vault, target)
        write_note(vault, "created.md", "created mid scan")
        upsert_note(db, vault, "created.md")
        saved.append(target)

    def save_midway(path: str, raw: str) -> Any:
        parsed.append(path)
        if len(parsed) == 10:
            # The scan holds no lock while it reads notes, so another
            # thread's save goes through rather than deadlocking.
            thread = threading.Thread(target=save_from_another_thread)
            thread.start()
            thread.join(timeout=10)
            assert saved, "the save from another thread did not finish"
        return real_parse(path, raw)

    monkeypatch.setattr(indexer, "parse_note", save_midway)
    rebuild_index(db, vault)

    target = saved[0]
    assert [hit.path for hit in search_notes(db, "freshly")] == [target]
    stale_word = f"word{target.removeprefix('n').removesuffix('.md')}"
    assert not search_notes(db, stale_word)
    assert [hit.path for hit in search_notes(db, "created")] == ["created.md"]
    assert _rowids_match(db)
    assert _version(db) == 5
