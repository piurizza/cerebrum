from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.index.search_query import (
    ParsedQuery,
    PropertyFilter,
    fts_query,
    parse_query,
)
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
    _add_task_columns(conn)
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
    "properties",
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


def _add_task_columns(conn: sqlite3.Connection) -> None:
    """The columns of index version 9. The scan that follows fills them."""
    there = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
    for name, kind in (
        ("in_progress", "INTEGER NOT NULL DEFAULT 0"),
        ("heading", "TEXT"),
        ("indent", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if there and name not in there:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {kind}")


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
# the file's mtime, then the path. A note that says which one replaced it comes
# after all the others. SQLite sorts a missing date last under
# DESC. A search row's rowid is its note's
# `id` (index version 5, see schema.sql), which is what the join goes by.
_RANKED_SEARCH = """
    SELECT n.path, n.title, n.tags, n.created, n.updated, n.description,
           bm25(notes_fts, 5.0, 1.0) AS rank_score
    FROM notes_fts
    JOIN notes n ON n.id = notes_fts.rowid
    WHERE notes_fts MATCH :words AND {scope}
    ORDER BY n.path IN (SELECT source_path FROM properties
                        WHERE key = 'superseded_by'),
             rank_score, n.updated DESC, n.mtime DESC, n.path
    LIMIT :limit
"""


def row_to_hit(row: sqlite3.Row) -> SearchHit:
    return SearchHit(
        **row_to_note_meta(row).model_dump(), description=row["description"]
    )


def search_hits_for_paths(
    conn: sqlite3.Connection, paths: list[str], scope: NoteScope = EVERY_NOTE
) -> dict[str, SearchHit]:
    """The search hit of each indexed note among `paths` that is in `scope`,
    by path. A path with no note (deleted since its vector was made) is left
    out."""
    if not paths:
        return {}
    where, params = scope.where()
    # One JSON argument, however many paths: no placeholder limit.
    with write_lock:
        rows = conn.execute(
            "SELECT path, title, tags, created, updated, description FROM notes "
            "WHERE path IN (SELECT value FROM json_each(:paths)) "
            f"AND {where}",  # noqa: S608 -- fixed clauses
            {**params, "paths": json.dumps(paths)},
        ).fetchall()
    return {row["path"]: row_to_hit(row) for row in rows}


SNIPPET_CHARS = 300

_NOT_REPLACED = NoteScope(
    filters=(PropertyFilter("superseded_by", ":", "*", excluded=True),)
)


def parse_for(
    conn: sqlite3.Connection, query: str, scope: NoteScope = EVERY_NOTE
) -> ParsedQuery:
    """`query` as this index reads it: `status:open` is a filter when a note
    has a `status`, and words otherwise."""

    def is_key(key: str) -> bool:
        if key in scope.keys:
            return True
        with write_lock:
            found = conn.execute("SELECT 1 FROM properties WHERE key = ?", (key,))
            return found.fetchone() is not None

    # A half character is no text to SQLite.
    return parse_query(query.encode(errors="replace").decode(), is_key)


def has_search_words(
    conn: sqlite3.Connection, query: str, scope: NoteScope = EVERY_NOTE
) -> bool:
    """Whether `query` has words to match, not only filters."""
    return bool(re.search(r"\w", parse_for(conn, query, scope).text))


def search_notes(
    conn: sqlite3.Connection,
    query: str,
    limit: int | None = None,
    *,
    match_all: bool = False,
    scope: NoteScope = EVERY_NOTE,
) -> list[SearchHit]:
    """Full-text search over title, description and body, backed by
    `notes_fts` (kept in sync with `notes` on every upsert/delete -- see
    index/indexer.py), narrowed by the `#tag` and `key:value`
    filters of `index/search_query.py`.

    A note matches when it has any of the query's words, or words starting
    with them, or one of its quoted phrases (`fts_query`). Results are ranked
    by relevance (`bm25`, title and description above body), the most
    recently updated note first among equals. A query of only filters lists
    every note they keep, by path. `limit` caps the result after the tag
    filter. Only notes in `scope` are searched. A hit's `score` is its `bm25`
    turned around, so that higher is better. With `match_all`, a note must
    have every word and phrase (hybrid search's strong keyword list).
    """
    parsed = parse_for(conn, query, scope)
    words = fts_query(parsed.text, match_all=match_all)
    if not words and not parsed.is_listing:
        return []

    where, params = scope.narrowed(parsed.filters).where()
    # Without a tag filter the database can stop at `limit`; with one it
    # cannot know how many rows will pass, so the cap is applied below.
    capped = limit is not None and not parsed.has_tags
    params["limit"] = limit if capped else -1
    if words:
        sql = _RANKED_SEARCH.format(scope=where)
        params["words"] = words
    else:
        sql = (
            "SELECT path, title, tags, created, updated, description, "
            "NULL AS rank_score "
            f"FROM notes WHERE {where} "  # noqa: S608 -- fixed clauses
            "ORDER BY path LIMIT :limit"
        )
    with write_lock:
        rows = conn.execute(sql, params).fetchall()
    # Build a hit only for a row that passes the tag filter, and stop at the
    # limit, so a capped search over many matches builds at most `limit`.
    matching: list[SearchHit] = []
    for row in rows:
        if limit is not None and len(matching) >= limit:
            break
        if parsed.matches(json.loads(row["tags"])):
            hit = row_to_hit(row)
            if row["rank_score"] is not None:
                hit.score = -row["rank_score"]
            matching.append(hit)
    return matching


def paths_with_every_word(
    conn: sqlite3.Connection,
    query: str,
    paths: list[str],
    scope: NoteScope = EVERY_NOTE,
) -> set[str]:
    """Those of `paths` whose note has every word and phrase of `query`."""
    sql = """
        SELECT n.path
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    words = fts_query(parse_for(conn, query, scope).text, match_all=True)
    with write_lock:
        rows = conn.execute(sql, (json.dumps(paths), words)).fetchall()
    return {row["path"] for row in rows}


def replaced_notes(conn: sqlite3.Connection, paths: list[str]) -> dict[str, str]:
    """Those of `paths` with a `superseded_by`, and what it says."""
    sql = """
        SELECT source_path, group_concat(written, ', ') AS written FROM properties
        WHERE key = 'superseded_by' AND source_path IN (SELECT value FROM json_each(?))
        GROUP BY source_path
    """
    with write_lock:
        rows = conn.execute(sql, (json.dumps(paths),)).fetchall()
    return {row["source_path"]: row["written"] for row in rows}


def count_notes(conn: sqlite3.Connection) -> int:
    with write_lock:
        count: int = conn.execute("SELECT count(*) FROM notes").fetchone()[0]
    return count


def paths_with(conn: sqlite3.Connection, term: str, limit: int) -> set[str]:
    """The notes that match the FTS5 term `term`, at most `limit` of them."""
    sql = """
        SELECT n.path
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE notes_fts MATCH ?
        LIMIT ?
    """
    with write_lock:
        return {row["path"] for row in conn.execute(sql, (term, limit))}


def ranked_notes(conn: sqlite3.Connection, match: str, limit: int) -> list[SearchHit]:
    """The best `limit` notes for the FTS5 query `match`, ranked and scored as
    in `search_notes`. Without those another note replaced."""
    where, params = _NOT_REPLACED.where()
    params.update(words=match, limit=limit)
    with write_lock:
        rows = conn.execute(_RANKED_SEARCH.format(scope=where), params).fetchall()
    hits = []
    for row in rows:
        hit = row_to_hit(row)
        hit.score = -row["rank_score"]
        hits.append(hit)
    return hits


def snippets(
    conn: sqlite3.Connection,
    query: str,
    paths: list[str],
    scope: NoteScope = EVERY_NOTE,
) -> dict[str, str]:
    """The text around the words of `query` in the body of each of `paths`
    that has any, on one line, by path."""
    return snippets_of(conn, fts_query(parse_for(conn, query, scope).text), paths)


def snippets_of(
    conn: sqlite3.Connection, match: str, paths: list[str]
) -> dict[str, str]:
    """`snippets` for an FTS5 query."""
    if not match or not paths:
        return {}
    sql = """
        SELECT n.path, snippet(notes_fts, 1, char(2), '', '…', 24) AS text
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    with write_lock:
        rows = conn.execute(sql, (json.dumps(paths), match)).fetchall()
    # Without a match in the body it would be the start of the note: the mark
    # says there is one.
    return {row["path"]: _cut(row["text"]) for row in rows if "\x02" in row["text"]}


def marked_bodies(
    conn: sqlite3.Connection, query: str, paths: list[str]
) -> dict[str, str]:
    """By path, the body of each of `paths` that has words of `query`, or a title
    that does, with each word between a \\x02 and a \\x03."""
    match = fts_query(parse_for(conn, query).text)
    if not match or not paths:
        return {}
    sql = """
        SELECT n.path, highlight(notes_fts, 1, char(2), char(3)) AS body
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    with write_lock:
        rows = conn.execute(sql, (json.dumps(paths), match)).fetchall()
    return {row["path"]: row["body"] for row in rows}


def _cut(marked: str) -> str:
    """A snippet on one line and at most about `SNIPPET_CHARS` long: SQLite
    counts words, and a line of Chinese, a long address or a rule of dashes
    is one word. `marked` has a \\x02 before each matching word."""
    text = " ".join(marked.split())
    if len(text) > SNIPPET_CHARS:
        start = max(0, text.index("\x02") - SNIPPET_CHARS // 4)
        end = start + SNIPPET_CHARS
        cut = text[start:end].strip("…")
        text = f"{'…' if start else ''}{cut}{'…' if end < len(text) else ''}"
    return text.replace("\x02", "")
