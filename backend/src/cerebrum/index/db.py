from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from cerebrum.index.search_query import parse_query
from cerebrum.notes.models import NoteMeta, SearchHit

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# The app holds a single sqlite3.Connection for its lifetime, shared across
# every request handler (some run in Starlette's threadpool, one runs on
# the event loop). WAL + busy_timeout (below) let concurrent readers and
# writers avoid instant "database is locked" errors, but SQLite's
# "in a transaction" state is still tracked per-connection, not per-caller:
# without serializing writers, one thread's commit could flush another
# thread's in-progress statements. write_lock makes each multi-statement
# write sequence (see index/indexer.py) fully atomic with respect to every
# other writer.
#
# This guards single-statement READS too, not just multi-statement writes
# (same rationale as auth_db.py's auth_write_lock, which documents this
# exact failure mode from direct reproduction): Python's sqlite3 driver
# does not support true concurrent statement execution from multiple
# threads against one Connection object, even when the SQL itself is
# read-only and logically safe to interleave. An unlocked read racing a
# concurrent thread's locked write can surface as a raw
# `sqlite3.InterfaceError('bad parameter or other API misuse')`, not a
# clean application-level exception -- so list_notes, search_notes, and
# rebuild_index's own read (index/indexer.py) all take this lock around
# their `conn.execute(...)` calls too.
write_lock = threading.Lock()

# Called after a note's rows are written, with `write_lock` held, so the
# embedding worker (`search/worker.py`) knows a vector may be missing. A hook
# must only set a flag: it runs inside a save.
_note_written_hooks: list[Callable[[], None]] = []


def add_note_written_hook(hook: Callable[[], None]) -> None:
    if hook not in _note_written_hooks:
        _note_written_hooks.append(hook)


def remove_note_written_hook(hook: Callable[[], None]) -> None:
    if hook in _note_written_hooks:
        _note_written_hooks.remove(hook)


def note_written() -> None:
    for hook in tuple(_note_written_hooks):
        hook()


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return _prepare(sqlite3.connect(db_path, check_same_thread=False))


def connect_in_memory() -> sqlite3.Connection:
    """An index kept only in memory, for a vault whose folder is missing
    while its index file would live inside it: opening that file would
    create the folder. Rebuilt from the notes like any index once the
    folder appears."""
    return _prepare(sqlite3.connect(":memory:", check_same_thread=False))


def _prepare(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    # In WAL mode NORMAL is still safe against corruption: a power cut can
    # only lose the last commits, which the next scan rebuilds from the
    # notes (the index is derived data). FULL fsyncs every commit, and each
    # saved note is its own commit.
    conn.execute("PRAGMA synchronous = NORMAL")
    _drop_index_without_note_ids(conn)
    conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
    _load_sqlite_vec(conn)
    return conn


# Every table that holds a note's rows. `notes.id` (index version 5) changes
# the primary key of `notes` and the columns of `notes_fts`, which
# `CREATE TABLE IF NOT EXISTS` cannot do to a table that exists, so an index
# made without the column is emptied instead: it is derived data, and its
# next scan (the version reset below) fills it again. `note_vectors` goes
# too, as its notes are no longer known to the scan that follows, which would
# leave a vector for every note deleted meanwhile. The old `idx_links_source`
# and `idx_tasks_source` go with their tables.
_NOTE_TABLES = (
    "notes_fts",
    "notes",
    "links",
    "wikilinks",
    "tasks",
    "note_vectors",
    "note_problems",
)


def _drop_index_without_note_ids(conn: sqlite3.Connection) -> None:
    """Empties an index whose `notes` table has no `id` column: one made by
    index version 4 or by version 5 before it had the column (the file's
    `user_version` cannot tell the second from the finished version 5, the
    column can). It is left at `user_version` 0, so a scan rebuilds it."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(notes)")}
    if not columns or "id" in columns:
        return
    logger.info("Index has no note ids; dropping it to be rebuilt from the notes")
    # One transaction (sqlite3 opens none for DDL by itself): a crash midway
    # must not leave `notes` gone and the other note tables, or a version
    # that calls the index current, behind.
    conn.execute("BEGIN")
    try:
        for table in _NOTE_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.execute("PRAGMA user_version = 0")
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _load_sqlite_vec(conn: sqlite3.Connection) -> None:
    """Load sqlite-vec's distance functions where this Python's sqlite3 can
    load extensions at all (some builds leave the method out). Never fails:
    without it `distance_engine` says "python" and vectors are ranked in
    Python instead."""
    if not hasattr(conn, "enable_load_extension"):
        return
    try:
        # pylint: disable-next=import-outside-toplevel
        import sqlite_vec

        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
    except Exception:
        logger.info("sqlite-vec is not available; ranking vectors in Python")


def distance_engine(conn: sqlite3.Connection) -> str:
    """Which engine ranks vectors on this connection: "sqlite-vec" when its
    functions loaded, else "python"."""
    try:
        with write_lock:
            conn.execute("SELECT vec_version()").fetchone()
    except sqlite3.Error:
        return "python"
    return "sqlite-vec"


def row_to_note_meta(row: sqlite3.Row) -> NoteMeta:
    return NoteMeta(
        path=row["path"],
        title=row["title"],
        tags=json.loads(row["tags"]),
        created=datetime.fromisoformat(row["created"]) if row["created"] else None,
        updated=datetime.fromisoformat(row["updated"]) if row["updated"] else None,
    )


def list_notes(conn: sqlite3.Connection) -> list[NoteMeta]:
    with write_lock:
        rows = conn.execute(
            "SELECT path, title, tags, created, updated FROM notes ORDER BY path"
        ).fetchall()
    return [row_to_note_meta(row) for row in rows]


# Title-plus-description counts five times as much as the body (KTD4). The
# score is not rounded: `bm25` values are small, and rounding them to a few
# decimals made unlike notes tie. Notes with exactly equal scores (the same
# words, as in two copies of a note) go to the most recently updated, then
# the file's mtime, then the path. SQLite sorts a missing date last under
# DESC. A search row's rowid is its note's
# `id` (index version 5, see schema.sql), which is what the join goes by.
_RANKED_SEARCH = """
    SELECT n.path, n.title, n.tags, n.created, n.updated, n.description
    FROM notes_fts
    JOIN notes n ON n.id = notes_fts.rowid
    WHERE notes_fts MATCH ?
    ORDER BY bm25(notes_fts, 5.0, 1.0),
             n.updated DESC, n.mtime DESC, n.path
"""


def _row_to_hit(row: sqlite3.Row) -> SearchHit:
    return SearchHit(
        **row_to_note_meta(row).model_dump(), description=row["description"]
    )


def search_hits_for_paths(
    conn: sqlite3.Connection, paths: list[str]
) -> dict[str, SearchHit]:
    """The search hit of each indexed note among `paths`, by path. A path
    with no note (deleted since its vector was made) is left out."""
    if not paths:
        return {}
    # One JSON argument, however many paths: no placeholder limit.
    with write_lock:
        rows = conn.execute(
            "SELECT path, title, tags, created, updated, description FROM notes "
            "WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(paths),),
        ).fetchall()
    return {row["path"]: _row_to_hit(row) for row in rows}


def has_search_words(query: str) -> bool:
    """Whether `query` has words to match, not only `#tag` filters."""
    return bool(re.findall(r"\w+", parse_query(query).text))


def search_notes(
    conn: sqlite3.Connection,
    query: str,
    limit: int | None = None,
    *,
    match_all: bool = False,
) -> list[SearchHit]:
    """Full-text search over title, description and body, backed by
    `notes_fts` (kept in sync with `notes` on every upsert/delete -- see
    index/indexer.py), narrowed by the `#tag` / `-#tag` syntax in
    `index/search_query.py`.

    Each word in `query` becomes an FTS5 prefix term, and a note matches
    when it has any of them. Results are ranked by relevance (`bm25`, title
    and description above body), the most recently updated note first among
    equals. A query of only tags lists every note carrying them, by path.
    `limit` caps the result after the tag filter. With `match_all`, a
    note must have every word (hybrid search's strong keyword list).
    """
    parsed = parse_query(query)
    terms = re.findall(r"\w+", parsed.text)
    if not terms and not parsed.has_tags:
        return []

    # Without a tag filter the database can stop at `limit`; with one it
    # cannot know how many rows will pass, so the cap is applied below.
    sql_limit = limit if limit is not None and not parsed.has_tags else None
    with write_lock:
        if terms:
            sql = _RANKED_SEARCH
            # Each term is quoted so a word like OR, AND or NOT is a plain
            # word, not an FTS5 operator. Terms are `\w+`: nothing to escape.
            joiner = " AND " if match_all else " OR "
            args: list[str | int] = [joiner.join(f'"{term}"*' for term in terms)]
        else:
            sql = (
                "SELECT path, title, tags, created, updated, description "
                "FROM notes ORDER BY path"
            )
            args = []
        if sql_limit is not None:
            sql, args = f"{sql} LIMIT ?", [*args, sql_limit]
        rows = conn.execute(sql, args).fetchall()
    # Build a hit only for a row that passes the tag filter, and stop at the
    # limit, so a capped search over many matches builds at most `limit`.
    matching: list[SearchHit] = []
    for row in rows:
        if limit is not None and len(matching) >= limit:
            break
        if parsed.matches(json.loads(row["tags"])):
            matching.append(_row_to_hit(row))
    return matching
