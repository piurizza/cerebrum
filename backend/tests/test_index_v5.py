"""Index version 5: search rows share the note's rowid, a rescan commits in
batches, and the vector table exists (U2, KTD8)."""

from __future__ import annotations

import os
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
    # Search matches prefixes, so "word2" also finds n20..n29.
    assert target not in [hit.path for hit in search_notes(db, stale_word)]
    assert [hit.path for hit in search_notes(db, "created")] == ["created.md"]
    assert _rowids_match(db)
    assert _version(db) == 5


def _save_like_0_7_1(db: sqlite3.Connection, path: str) -> None:
    """A save the way 0.7.1 writes it into a version 5 index it accepts:
    the search row is dropped by path and added again on a new rowid.

    The new rowid is set past every note's so the rows go out of step
    whatever order the folder walk indexed the notes in (0.7.1 lets
    SQLite pick it, which reuses the old one only for the newest row)."""
    with db:
        row = db.execute(
            "SELECT title, body FROM notes_fts WHERE path = ?", (path,)
        ).fetchone()
        db.execute("DELETE FROM notes_fts WHERE path = ?", (path,))
        db.execute(
            "INSERT INTO notes_fts (rowid, path, title, body) VALUES "
            "((SELECT MAX(rowid) FROM notes) + 1, ?, ?, ?)",
            (path, row[0], row[1]),
        )


def test_one_malformed_note_does_not_wipe_search_at_every_rescan(
    vault: Path, db: sqlite3.Connection
) -> None:
    """A note that can't be parsed doesn't hold the backfill back: the
    version is bumped once, the search table is emptied only that once,
    and the other notes stay searchable on every later rescan."""
    _write_notes(vault, 3)
    (vault / "broken.md").write_text("---\ntitle: [unclosed\n---\nx\n", "utf-8")
    rebuild_index(db, vault)
    _make_version_4(db)

    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        rebuild_index(db, vault)
        rebuild_index(db, vault)
        rebuild_index(db, vault)
    finally:
        db.set_trace_callback(None)

    wipes = [s for s in statements if s.strip() == "DELETE FROM notes_fts"]
    assert len(wipes) == 1
    assert _version(db) == 5
    assert indexer.index_is_current(db)
    assert [hit.path for hit in search_notes(db, "word1")] == ["n1.md"]


def test_an_index_saved_into_by_0_7_1_is_rewritten_by_the_next_rescan(
    vault: Path, db: sqlite3.Connection
) -> None:
    """A downgrade to 0.7.1 and back: 0.7.1's saves put search rows on new
    rowids at version 5. The index is not current, and the next rescan
    rewrites every note, so search finds them all again."""
    _write_notes(vault, 5)
    rebuild_index(db, vault)
    _save_like_0_7_1(db, "n2.md")
    assert _version(db) == 5

    assert not indexer.index_is_current(db)
    rebuild_index(db, vault)

    assert indexer.index_is_current(db)
    assert _rowids_match(db)
    for number in range(5):
        assert [hit.path for hit in search_notes(db, f"word{number}")] == [
            f"n{number}.md"
        ]


def test_a_stopped_rewrite_of_an_out_of_step_index_finishes_next_time(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rewrite runs as a backfill from version 4, so a scan stopped
    partway doesn't leave notes without a search row behind version 5."""
    _write_notes(vault, 10)
    rebuild_index(db, vault)
    _save_like_0_7_1(db, "n2.md")
    stop = threading.Event()
    real_parse = indexer.parse_note
    parsed: list[str] = []

    def stop_midway(path: str, raw: str) -> Any:
        parsed.append(path)
        if len(parsed) == 3:
            stop.set()
        return real_parse(path, raw)

    monkeypatch.setattr(indexer, "parse_note", stop_midway)
    rebuild_index(db, vault, stop=stop)
    assert _version(db) == 4

    monkeypatch.setattr(indexer, "parse_note", real_parse)
    rebuild_index(db, vault)
    assert _version(db) == 5
    assert _rowids_match(db)


def test_a_note_created_during_the_backfill_walk_keeps_its_search_row(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search table is emptied before the folder walk, so a note
    saved while the walk runs keeps the row its save wrote."""
    _write_notes(vault, 3)
    rebuild_index(db, vault)
    _make_version_4(db)
    real_walk = indexer.iter_note_paths

    def walk_then_save(root: Path) -> Any:
        paths = list(real_walk(root))
        write_note(vault, "late.md", "latecomer prose")
        upsert_note(db, vault, "late.md")
        return iter(paths)

    monkeypatch.setattr(indexer, "iter_note_paths", walk_then_save)
    rebuild_index(db, vault)

    assert [hit.path for hit in search_notes(db, "latecomer")] == ["late.md"]
    assert _rowids_match(db)


def test_a_failed_batch_is_written_again_one_note_at_a_time(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One note whose rows can't be written fails its batch; the batch is
    written again note by note, so only that note is left out, marked for
    the next rescan, and the backfill still completes."""
    _write_notes(vault, 5)
    rebuild_index(db, vault)
    _make_version_4(db)
    real_write = indexer._write_note_rows  # pylint: disable=protected-access

    def failing_write(conn: sqlite3.Connection, note: Any) -> None:
        if note.path == "n3.md":
            raise sqlite3.OperationalError("simulated write failure")
        real_write(conn, note)

    monkeypatch.setattr(indexer, "_write_note_rows", failing_write)
    rebuild_index(db, vault)

    for number in (0, 1, 2, 4):
        assert [hit.path for hit in search_notes(db, f"word{number}")] == [
            f"n{number}.md"
        ]
    assert not search_notes(db, "word3")
    mtime = db.execute("SELECT mtime FROM notes WHERE path = 'n3.md'").fetchone()[0]
    assert mtime == -1
    assert _version(db) == 5

    monkeypatch.setattr(indexer, "_write_note_rows", real_write)
    rebuild_index(db, vault)
    assert [hit.path for hit in search_notes(db, "word3")] == ["n3.md"]
    assert _rowids_match(db)


def test_a_save_with_the_same_mtime_but_another_size_counts_as_changed(
    vault: Path,
) -> None:
    """On a filesystem with a coarse clock a save can keep the mtime; the
    size still tells the scan the file changed since it read it."""
    write_note(vault, "a.md", "short")
    note = indexer._read_note(vault, "a.md")  # pylint: disable=protected-access
    mtime = (vault / "a.md").stat().st_mtime
    (vault / "a.md").write_text("a rather longer body now", encoding="utf-8")
    os.utime(vault / "a.md", (mtime, mtime))

    assert indexer._changed_since_read(vault, note)  # pylint: disable=protected-access
