"""The version of what the index holds, and whether an index is at it."""

from __future__ import annotations

import sqlite3

from cerebrum.index.db import write_lock

# Bumped whenever a schema change means an unchanged-mtime note can no
# longer be trusted to already have every derived row it should -- the
# `tasks` table is the first case (see rebuild_index's user_version
# check below). SQLite's PRAGMA user_version is a single integer stored
# in the database file header for exactly this purpose; a database that
# predates this constant (including a brand-new one, which starts at 0)
# reads back 0 and gets one forced full rescan. Version 2 adds the
# `wikilinks` table. Version 3 numbers task lines from the top of the
# file, frontmatter included, where earlier versions counted from the
# body python-frontmatter returns. Version 4 adds each note's
# frontmatter `description`, stored on `notes` and searched with the title.
# Version 5 keys each `notes_fts` row by its note's `notes.id` (KTD8) and
# adds the vector table. An index made without `notes.id` (version 4, or an
# earlier build of version 5) is emptied when it is opened (`index/db.py`),
# then the backfill writes every note again. Version 6 reads the frontmatter
# of a file that starts with a byte order mark, indexed as body text before.
# Version 7 takes only YAML keys for frontmatter: text between two rules at
# the top of a note, or a first line `{`, is body text. Version 8 adds the
# `properties` table. Version 9 adds what a task has besides its text.
INDEX_VERSION = 9


def index_is_current(conn: sqlite3.Connection) -> bool:
    """Whether a full scan already built this index at the current schema.
    `rebuild_index` is the only writer of the index's `PRAGMA user_version`
    and sets it to `INDEX_VERSION` only at the end of a backfill
    that was not stopped, so the version says "indexed before": a new
    index reads 0, and an older one needs a backfill. An empty vault
    indexed before counts."""
    with write_lock:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    return bool(version == INDEX_VERSION)
