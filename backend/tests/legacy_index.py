"""Index files as releases before the note ids made them, for the upgrade
tests: `notes` keyed by its TEXT path, a search table with a `path` column,
and the two indexes that only repeated a primary key's first column."""

from __future__ import annotations

import sqlite3
from pathlib import Path

_OLD_NOTES = """
    CREATE TABLE notes (
        path         TEXT PRIMARY KEY,
        title        TEXT NOT NULL,
        tags         TEXT NOT NULL DEFAULT '[]',
        created      TEXT,
        updated      TEXT,
        {description}
        content_hash TEXT NOT NULL,
        mtime        REAL NOT NULL
    );
"""

_OLD_REST = """
    CREATE TABLE links (
        source_path TEXT NOT NULL,
        target_path TEXT NOT NULL,
        link_text   TEXT,
        PRIMARY KEY (source_path, target_path, link_text)
    );
    CREATE INDEX idx_links_target ON links(target_path);
    CREATE INDEX idx_links_source ON links(source_path);
    CREATE TABLE wikilinks (
        source_path TEXT NOT NULL,
        target      TEXT NOT NULL,
        name_key    TEXT NOT NULL,
        link_text   TEXT
    );
    CREATE INDEX idx_wikilinks_name ON wikilinks(name_key);
    CREATE INDEX idx_wikilinks_source ON wikilinks(source_path);
    CREATE VIRTUAL TABLE notes_fts USING fts5(
        path UNINDEXED, title, body, tokenize='porter'
    );
    CREATE TABLE tasks (
        source_path TEXT NOT NULL,
        line        INTEGER NOT NULL,
        checked     INTEGER NOT NULL,
        text        TEXT NOT NULL,
        PRIMARY KEY (source_path, line)
    );
    CREATE INDEX idx_tasks_source ON tasks(source_path);
"""

_OLD_VECTORS = """
    CREATE TABLE note_vectors (
        path         TEXT PRIMARY KEY,
        content_hash TEXT NOT NULL,
        model        TEXT NOT NULL,
        vector       BLOB
    );
"""


def make_legacy_index(
    path: Path,
    *,
    version: int,
    notes: dict[str, str],
    vectors: bool = False,
    description_column: bool = True,
) -> None:
    """Writes an index file at `user_version` `version` holding `notes`
    (path to body), the way a build without note ids left it: search rows
    numbered unlike their notes, a `path` column on them, and, with
    `vectors`, a vector for each note."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        description = "description  TEXT," if description_column else ""
        conn.executescript(_OLD_NOTES.format(description=description) + _OLD_REST)
        if vectors:
            conn.executescript(_OLD_VECTORS)
        for offset, (note_path, body) in enumerate(notes.items()):
            conn.execute(
                "INSERT INTO notes (path, title, content_hash, mtime) "
                "VALUES (?, ?, 'old', 0)",
                (note_path, note_path),
            )
            conn.execute(
                "INSERT INTO notes_fts (rowid, path, title, body) VALUES (?, ?, ?, ?)",
                (1000 + offset, note_path, note_path, body),
            )
            conn.execute(
                "INSERT INTO links (source_path, target_path, link_text) "
                "VALUES (?, 'gone.md', 'stale')",
                (note_path,),
            )
            conn.execute(
                "INSERT INTO tasks (source_path, line, checked, text) "
                "VALUES (?, 1, 0, 'stale')",
                (note_path,),
            )
            if vectors:
                conn.execute(
                    "INSERT INTO note_vectors (path, content_hash, model, vector) "
                    "VALUES (?, 'old', 'm', NULL)",
                    (note_path,),
                )
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    finally:
        conn.close()
