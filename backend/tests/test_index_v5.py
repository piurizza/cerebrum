"""Index version 5: search rows are keyed by the note's `id`, a rescan commits
in batches, and the vector table exists (U2, KTD8)."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from cerebrum.index import db as db_module
from cerebrum.index import indexer
from cerebrum.index.db import connect, list_notes, search_notes
from cerebrum.index.indexer import (
    _SCHEMA_BACKFILL_VERSION,
    index_is_current,
    rebuild_index,
    remove_note,
    upsert_note,
)
from cerebrum.notes.service import move_note, write_note
from tests.legacy_index import make_legacy_index


def _write_notes(vault: Path, count: int) -> None:
    for number in range(count):
        write_note(vault, f"n{number}.md", f"word{number} shared body text")


def _version(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA user_version").fetchone()[0])


def _rowids_match(db: sqlite3.Connection) -> bool:
    """Every note has exactly one search row, and that row's rowid is the
    note's id."""
    ids = sorted(row[0] for row in db.execute("SELECT id FROM notes"))
    rowids = sorted(row[0] for row in db.execute("SELECT rowid FROM notes_fts"))
    return ids == rowids


def _ids(db: sqlite3.Connection) -> dict[str, int]:
    return {row[0]: row[1] for row in db.execute("SELECT path, id FROM notes")}


def _make_backfill_due(db: sqlite3.Connection) -> None:
    """The index as a scan leaves it before it finishes: every note is
    written again on the next one."""
    db.execute("PRAGMA user_version = 4")


def _hits(db: sqlite3.Connection, query: str) -> list[str]:
    return [hit.path for hit in search_notes(db, query)]


def _count_parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real_parse = indexer.parse_note

    def counting(path: str, raw: str) -> Any:
        calls.append(path)
        return real_parse(path, raw)

    monkeypatch.setattr(indexer, "parse_note", counting)
    return calls


_OLD_BODIES = {f"n{number}.md": f"word{number} shared body text" for number in range(5)}


@pytest.mark.parametrize("version", [4, 5])
def test_an_index_made_without_note_ids_is_rebuilt_once(
    vault: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """Covers AE6. Version 4 is the 0.7.1 index; version 5 with no `id` is
    the unreleased build before the column existed, which `user_version`
    alone cannot tell from a finished version 5."""
    _write_notes(vault, 5)
    index_path = vault / ".cerebrum" / "index.sqlite3"
    make_legacy_index(index_path, version=version, notes=_OLD_BODIES, vectors=True)

    db = connect(index_path)
    try:
        columns = [row[1] for row in db.execute("PRAGMA table_info(notes)")]
        assert columns[0] == "id"
        assert [row[1] for row in db.execute("PRAGMA table_info(notes_fts)")] == [
            "title",
            "body",
        ]
        assert _version(db) == 0
        assert not index_is_current(db)
        for table in ("notes", "notes_fts", "links", "tasks", "note_vectors"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

        rebuild_index(db, vault)

        assert _version(db) == _SCHEMA_BACKFILL_VERSION
        assert index_is_current(db)
        assert _rowids_match(db)
        for number in range(5):
            assert _hits(db, f"word{number}") == [f"n{number}.md"]
        # What the old index held about the notes is gone with it.
        assert (
            db.execute(
                "SELECT COUNT(*) FROM links WHERE link_text = 'stale'"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT COUNT(*) FROM tasks WHERE text = 'stale'").fetchone()[0]
            == 0
        )

        parses = _count_parses(monkeypatch)
        rebuild_index(db, vault)
        assert not parses
    finally:
        db.close()


def test_an_old_index_loses_its_redundant_indexes_and_its_search_path_column(
    vault: Path,
) -> None:
    index_path = vault / ".cerebrum" / "index.sqlite3"
    make_legacy_index(index_path, version=5, notes=_OLD_BODIES)

    db = connect(index_path)
    try:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
        assert {"idx_links_source", "idx_tasks_source"}.isdisjoint(names)
        assert "idx_notes_mtime" in names
    finally:
        db.close()


def test_an_old_index_is_dropped_whole_or_not_at_all(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure midway through dropping an old index (here a table name
    that is not valid SQL, after `notes` went) leaves it as it was: never
    `notes` gone with the other tables and the old version still there."""
    index_path = vault / ".cerebrum" / "index.sqlite3"
    make_legacy_index(index_path, version=5, notes=_OLD_BODIES)
    monkeypatch.setattr(db_module, "_NOTE_TABLES", ("notes", "not a table"))

    with pytest.raises(sqlite3.OperationalError):
        connect(index_path)

    raw = sqlite3.connect(index_path)
    try:
        names = {row[0] for row in raw.execute("SELECT name FROM sqlite_master")}
        assert {"notes", "notes_fts", "links"} <= names
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 5
    finally:
        raw.close()


def test_a_note_in_an_old_index_deleted_meanwhile_is_not_kept(vault: Path) -> None:
    """The old index knew notes the vault no longer has: the rebuilt one
    must not, and neither may the vectors table."""
    write_note(vault, "kept.md", "kept words")
    index_path = vault / ".cerebrum" / "index.sqlite3"
    make_legacy_index(
        index_path,
        version=5,
        notes={"kept.md": "kept words", "gone.md": "gone words"},
        vectors=True,
    )

    db = connect(index_path)
    try:
        rebuild_index(db, vault)
        assert [note.path for note in list_notes(db)] == ["kept.md"]
        assert not search_notes(db, "gone")
        assert db.execute("SELECT COUNT(*) FROM note_vectors").fetchone()[0] == 0
    finally:
        db.close()


def test_a_finished_index_is_not_dropped_when_opened_again(
    vault: Path, db: sqlite3.Connection
) -> None:
    _write_notes(vault, 3)
    rebuild_index(db, vault)
    ids = _ids(db)
    path = vault / ".cerebrum" / "index.sqlite3"
    db.close()

    reopened = connect(path)
    try:
        assert _ids(reopened) == ids
        assert index_is_current(reopened)
        assert _rowids_match(reopened)
    finally:
        reopened.close()


def test_a_note_saved_twice_keeps_one_search_row_with_its_id(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "other.md", "unrelated")
    upsert_note(db, vault, "other.md")
    write_note(vault, "a.md", "first version")
    upsert_note(db, vault, "a.md")
    write_note(vault, "a.md", "second version")
    upsert_note(db, vault, "a.md")

    assert db.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0] == 2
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

    fts_deletes = [s for s in statements if "DELETE FROM notes_fts" in s]
    assert fts_deletes
    assert all("WHERE rowid" in s for s in fts_deletes)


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

    assert _hits(db, "words") == ["b.md"]
    assert db.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0] == 1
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
    _make_backfill_due(db)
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
    # Every search row left belongs to a note by rowid.
    orphans = db.execute(
        "SELECT COUNT(*) FROM notes_fts f LEFT JOIN notes n ON n.id = f.rowid "
        "WHERE n.id IS NULL"
    ).fetchone()[0]
    assert orphans == 0
    assert len(list_notes(db)) == 450

    monkeypatch.setattr(indexer, "parse_note", real_parse)
    rebuild_index(db, vault)
    assert _version(db) == _SCHEMA_BACKFILL_VERSION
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
    _make_backfill_due(db)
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
    assert _version(db) == _SCHEMA_BACKFILL_VERSION


def test_note_ids_survive_a_delete_and_a_vacuum(
    vault: Path, db: sqlite3.Connection
) -> None:
    """The reason `notes.id` is explicit: with a TEXT primary key the rowid
    is implicit and VACUUM may renumber it, which would point every search
    row at another note."""
    _write_notes(vault, 6)
    rebuild_index(db, vault)
    remove_note(db, "n1.md")
    remove_note(db, "n3.md")
    before = _ids(db)

    db.execute("VACUUM")

    assert _ids(db) == before
    assert _rowids_match(db)
    for number in (0, 2, 4, 5):
        assert _hits(db, f"word{number}") == [f"n{number}.md"]
    assert not search_notes(db, "word1")


def test_a_note_deleted_and_saved_again_has_one_current_search_row(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "a.md", "alpha words")
    write_note(vault, "b.md", "bravo words")
    upsert_note(db, vault, "a.md")
    upsert_note(db, vault, "b.md")

    # `b.md` held the highest id: its number may be handed to the next note.
    remove_note(db, "b.md")
    write_note(vault, "c.md", "charlie words")
    upsert_note(db, vault, "c.md")
    write_note(vault, "b.md", "bravo again")
    upsert_note(db, vault, "b.md")

    assert _rowids_match(db)
    assert _hits(db, "charlie") == ["c.md"]
    assert _hits(db, "again") == ["b.md"]
    assert _hits(db, "bravo") == ["b.md"]
    assert sorted(_hits(db, "words")) == ["a.md", "c.md"]


def test_search_follows_a_rename_and_a_delete(
    vault: Path, db: sqlite3.Connection
) -> None:
    write_note(vault, "old.md", "unique rename words")
    write_note(vault, "other.md", "unrelated words")
    rebuild_index(db, vault)

    move_note(vault, "old.md", "new.md")
    remove_note(db, "old.md")
    upsert_note(db, vault, "new.md")

    assert _rowids_match(db)
    assert _hits(db, "rename") == ["new.md"]

    (vault / "new.md").unlink()
    remove_note(db, "new.md")

    assert _rowids_match(db)
    assert not search_notes(db, "rename")
    assert _hits(db, "unrelated") == ["other.md"]


def test_links_and_tasks_are_found_by_their_primary_key(db: sqlite3.Connection) -> None:
    """With no separate index on `source_path`, a delete by source still
    searches an index rather than scanning the table."""
    for sql in (
        "DELETE FROM links WHERE source_path = 'a.md'",
        "DELETE FROM tasks WHERE source_path = 'a.md'",
    ):
        plan = " ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}"))
        assert "SEARCH" in plan
        assert "sqlite_autoindex" in plan


def test_one_malformed_note_does_not_hold_the_backfill_back(
    vault: Path, db: sqlite3.Connection
) -> None:
    """A note that can't be parsed doesn't hold the backfill back: the
    version is bumped once, and later rescans write none of the other
    notes again while the broken one is still read each time."""
    _write_notes(vault, 3)
    (vault / "broken.md").write_text("---\ntitle: [unclosed\n---\nx\n", "utf-8")
    rebuild_index(db, vault)
    _make_backfill_due(db)
    rebuild_index(db, vault)
    assert _version(db) == _SCHEMA_BACKFILL_VERSION
    assert indexer.index_is_current(db)

    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        rebuild_index(db, vault)
        rebuild_index(db, vault)
    finally:
        db.set_trace_callback(None)

    assert not [s for s in statements if "INSERT INTO notes_fts" in s]
    assert _hits(db, "word1") == ["n1.md"]


def test_a_failed_batch_is_written_again_one_note_at_a_time(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One note whose rows can't be written fails its batch; the batch is
    written again note by note, so only that note is left as it was (its
    earlier rows kept), marked for the next rescan, and the backfill still
    completes."""
    _write_notes(vault, 5)
    rebuild_index(db, vault)
    _make_backfill_due(db)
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
    assert _hits(db, "word3") == ["n3.md"]
    mtime = db.execute("SELECT mtime FROM notes WHERE path = 'n3.md'").fetchone()[0]
    assert mtime == -1
    assert _version(db) == _SCHEMA_BACKFILL_VERSION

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


def test_an_upgrade_reads_the_frontmatter_after_a_byte_order_mark(
    vault: Path, db: sqlite3.Connection
) -> None:
    """Earlier versions indexed such a file with the frontmatter as text. Its
    mtime hasn't changed, so only the backfill reads it again."""
    (vault / "marked.md").write_bytes(b"\xef\xbb\xbf---\ntitle: Real\n---\nBody\n")
    rebuild_index(db, vault)
    db.execute("UPDATE notes SET title = 'marked'")
    db.execute("PRAGMA user_version = 5")
    db.commit()

    rebuild_index(db, vault)

    assert [note.title for note in list_notes(db)] == ["Real"]
