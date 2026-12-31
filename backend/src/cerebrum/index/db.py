from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from cerebrum.index.few_notes import reading_few
from cerebrum.index.index_file import (
    BUSY_TIMEOUT_MS,
    IndexFile,
    delete_index,
    is_damage,
    read_rows,
    transaction,
)
from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.index.search_query import (
    ParsedQuery,
    PropertyFilter,
    QueryTerm,
    fts_match,
    fts_query,
    parse_query,
    query_terms,
)
from cerebrum.index.word_index import WordIndex
from cerebrum.notes.models import NoteMeta, SearchHit

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Called after the `writing` block that wrote a note's rows, so the embedding
# worker (`search/worker.py`) knows a vector may be missing: inside the block, it
# would look before the rows are there to see. A hook must only set a flag: it
# runs inside a save.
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


def connect(db_path: Path) -> IndexFile:
    """The index in the file `db_path`, made when there is none."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        writer = _opened(db_path)
    except sqlite3.DatabaseError as exc:
        if not is_damage(exc):
            raise
        logger.error("the index %s is damaged (%s); it is built again", db_path, exc)
        delete_index(db_path)
        writer = _opened(db_path)
    index = IndexFile(writer, db_path, _prepare_connection)
    index.words = WordIndex(db_path)
    return index


def _opened(db_path: Path) -> sqlite3.Connection:
    return _prepared(
        sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
    )


def connect_in_memory() -> IndexFile:
    """An index kept only in memory, for a vault whose folder is missing
    while its index file would live inside it: opening that file would
    create the folder. Rebuilt from the notes like any index once the
    folder appears."""
    writer = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    return IndexFile(_prepared(writer))


def _prepared(writer: sqlite3.Connection) -> sqlite3.Connection:
    try:
        writer.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        _share(writer)
        # In WAL mode NORMAL is still safe against corruption: a power cut can
        # only lose the last commits, which the next scan rebuilds from the
        # notes (the index is derived data). FULL fsyncs every commit, and each
        # saved note is its own commit.
        writer.execute("PRAGMA synchronous = NORMAL")
        # One transaction: another process may be opening the file too, and a
        # crash midway must not leave some tables gone and others behind.
        with transaction(writer, "BEGIN IMMEDIATE"):
            _drop_index_without_note_ids(writer)
            _add_task_columns(writer)
            for statement in _statements(_SCHEMA_PATH.read_text(encoding="utf-8")):
                writer.execute(statement)
        _prepare_connection(writer)
    except BaseException:
        writer.close()
        raise
    return writer


def _share(conn: sqlite3.Connection) -> None:
    """Turns the write-ahead log on. SQLite gives up at once when another process
    is just opening the file, however long the busy timeout is."""
    until = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() > until:
                raise
            time.sleep(0.01)


def _statements(script: str) -> Iterator[str]:
    """One at a time: `executescript` would end the transaction first."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def _prepare_connection(conn: sqlite3.Connection) -> None:
    """What belongs to a connection, not to the file."""
    conn.row_factory = sqlite3.Row
    # Every word of the notes, with the number of notes that have it.
    conn.execute(
        "CREATE VIRTUAL TABLE temp.note_words USING fts5vocab(main, notes_fts, row)"
    )
    _load_sqlite_vec(conn)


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
    for table in _NOTE_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("PRAGMA user_version = 0")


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


def distance_engine(index: IndexFile) -> str:
    """Which engine ranks vectors on this connection: "sqlite-vec" when its
    functions loaded, else "python"."""
    try:
        with index.reading() as conn:
            conn.execute("SELECT vec_version()").fetchone()
    except sqlite3.Error:
        return "python"
    return "sqlite-vec"


def row_to_note_meta(row: Mapping[str, Any]) -> NoteMeta:
    return NoteMeta(
        path=row["path"],
        title=row["title"],
        tags=json.loads(row["tags"]),
        created=datetime.fromisoformat(row["created"]) if row["created"] else None,
        updated=datetime.fromisoformat(row["updated"]) if row["updated"] else None,
    )


def list_notes(index: IndexFile) -> list[NoteMeta]:
    with index.reading() as conn:
        rows = read_rows(
            conn, "SELECT path, title, tags, created, updated FROM notes ORDER BY path"
        )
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


def row_to_hit(row: Mapping[str, Any]) -> SearchHit:
    return SearchHit(
        **row_to_note_meta(row).model_dump(), description=row["description"]
    )


def search_hits_for_paths(
    index: IndexFile, paths: list[str], scope: NoteScope = EVERY_NOTE
) -> dict[str, SearchHit]:
    """The search hit of each indexed note among `paths` that is in `scope`,
    by path. A path with no note (deleted since its vector was made) is left
    out."""
    if not paths:
        return {}
    where, params = scope.where()
    # One JSON argument, however many paths: no placeholder limit.
    with index.reading() as conn:
        rows = read_rows(
            conn,
            "SELECT path, title, tags, created, updated, description FROM notes "
            "WHERE path IN (SELECT value FROM json_each(:paths)) "
            f"AND {where}",  # noqa: S608 -- fixed clauses
            {**params, "paths": json.dumps(paths)},
        )
    return {row["path"]: row_to_hit(row) for row in rows}


SNIPPET_CHARS = 300

_NOT_REPLACED = NoteScope(
    filters=(PropertyFilter("superseded_by", ":", "*", excluded=True),)
)


def parse_for(
    index: IndexFile, query: str, scope: NoteScope = EVERY_NOTE
) -> ParsedQuery:
    """`query` as this index reads it: `status:open` is a filter when a note
    has a `status`, and words otherwise."""

    def is_key(key: str) -> bool:
        if key in scope.keys:
            return True
        with index.reading() as conn:
            [found] = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM properties WHERE key = ?)", (key,)
            ).fetchone()
            return bool(found)

    # A half character is no text to SQLite.
    return parse_query(query.encode(errors="replace").decode(), is_key)


def has_search_words(
    index: IndexFile, query: str, scope: NoteScope = EVERY_NOTE
) -> bool:
    """Whether `query` has words to match, not only filters."""
    return bool(re.search(r"\w", parse_for(index, query, scope).text))


def search_notes(
    index: IndexFile,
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
    turned around, so that higher is better. Its `match` is set where the word
    index knew it. With `match_all`, a note must have every word and phrase
    (hybrid search's strong keyword list).
    """
    parsed = parse_for(index, query, scope)
    terms = query_terms(parsed.text, match_all=match_all)
    if not terms and not parsed.is_listing:
        return []

    scope = scope.narrowed(parsed.filters)
    if terms:
        rows = _ranked(
            index,
            terms,
            limit,
            match_all=match_all,
            scope=scope,
            keeps=parsed.matches if parsed.has_tags else None,
        )
    else:
        where, params = scope.where()
        sql = (
            "SELECT path, title, tags, created, updated, description, "
            "NULL AS rank_score "
            f"FROM notes WHERE {where} "  # noqa: S608 -- fixed clauses
            "ORDER BY path LIMIT :limit"
        )
        params["limit"] = -1 if limit is None or parsed.has_tags else limit
        with index.reading() as conn:
            rows = read_rows(conn, sql, params)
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
            if "has_every_word" in row:
                hit.match = "all" if row["has_every_word"] else "some"
            matching.append(hit)
    return matching


def _ranked(  # pylint: disable=too-many-arguments
    index: IndexFile,
    terms: list[list[QueryTerm]],
    limit: int | None,
    *,
    match_all: bool = False,
    scope: NoteScope = EVERY_NOTE,
    keeps: Callable[[list[str]], bool] | None = None,
) -> list[dict[str, Any]]:
    """The rows of `_RANKED_SEARCH`, from the word index where the vault has one.
    Without a tag filter (`keeps`) at most `limit`; with one maybe more, and not all
    of them pass it."""
    where, params = scope.where()
    with index.reading() as conn:
        if index.words is not None and limit is not None:
            rows = index.words.ranked(
                conn, terms, limit, every=match_all, scope=scope, keeps=keeps
            )
            if rows is not None:
                return rows
        params = {
            **params,
            "words": fts_match(terms, match_all=match_all),
            "limit": -1 if limit is None or keeps is not None else limit,
        }
        return read_rows(conn, _RANKED_SEARCH.format(scope=where), params)


def paths_with_every_word(
    index: IndexFile,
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
    words = fts_query(parse_for(index, query, scope).text, match_all=True)
    with reading_few(index, paths) as conn:
        rows = read_rows(conn, sql, (json.dumps(paths), words))
    return {row["path"] for row in rows}


def replaced_notes(index: IndexFile, paths: list[str]) -> dict[str, str]:
    """Those of `paths` with a `superseded_by`, and what it says."""
    sql = """
        SELECT source_path, group_concat(written, ', ') AS written FROM properties
        WHERE key = 'superseded_by' AND source_path IN (SELECT value FROM json_each(?))
        GROUP BY source_path
    """
    with index.reading() as conn:
        rows = read_rows(conn, sql, (json.dumps(paths),))
    return {row["source_path"]: row["written"] for row in rows}


def count_notes(index: IndexFile) -> int:
    with index.reading() as conn:
        count: int = conn.execute("SELECT count(*) FROM notes").fetchone()[0]
    return count


def notes_with(index: IndexFile, terms: list[QueryTerm], most: int) -> list[int]:
    """How many notes have each of `terms`; anything above `most` when it is more."""
    sql = f"""
        SELECT count(*) FROM
        (SELECT 1 FROM notes_fts WHERE notes_fts MATCH ? LIMIT {most + 1})
    """
    with index.reading() as conn:
        having = index.words.having(conn, terms) if index.words is not None else None
        return [
            conn.execute(sql, (str(term),)).fetchone()[0] if known is None else known
            for term, known in zip(terms, having or [None] * len(terms), strict=True)
        ]


def which_have(
    index: IndexFile,
    terms: list[QueryTerm],
    paths: list[str],
    *,
    in_title: bool = False,
) -> list[set[str]]:
    """For each of `terms`, those of `paths` whose note has it, with `in_title`
    in its title or its description."""
    column = "title : " if in_title else ""
    sql = """
        SELECT n.path
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    wanted = json.dumps(paths)
    with reading_few(index, paths) as conn:
        return [
            {row["path"] for row in read_rows(conn, sql, (wanted, f"{column}{term}"))}
            for term in terms
        ]


def ranked_notes(
    index: IndexFile, terms: list[list[QueryTerm]], limit: int
) -> list[SearchHit]:
    """The best `limit` notes with any of `terms`, ranked and scored as in
    `search_notes`. Without those another note replaced."""
    hits = []
    for row in _ranked(index, terms, limit, scope=_NOT_REPLACED):
        hit = row_to_hit(row)
        hit.score = -row["rank_score"]
        hits.append(hit)
    return hits


def snippets(
    index: IndexFile,
    query: str,
    paths: list[str],
    scope: NoteScope = EVERY_NOTE,
) -> dict[str, str]:
    """The text around the words of `query` in the body of each of `paths`
    that has any, on one line, by path."""
    return snippets_of(index, fts_query(parse_for(index, query, scope).text), paths)


def snippets_of(index: IndexFile, match: str, paths: list[str]) -> dict[str, str]:
    """`snippets` for an FTS5 query."""
    if not match or not paths:
        return {}
    sql = """
        SELECT n.path, snippet(notes_fts, 1, char(2), '', '…', 24) AS text
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    with reading_few(index, paths) as conn:
        rows = read_rows(conn, sql, (json.dumps(paths), match))
    # Without a match in the body it would be the start of the note: the mark
    # says there is one.
    return {row["path"]: _cut(row["text"]) for row in rows if "\x02" in row["text"]}


def marked_bodies(
    index: IndexFile, query: str, paths: list[str], longer_than: int
) -> dict[str, str]:
    """By path, the body of each of `paths` that has words of `query`, or a title
    that does, with each word between a \\x02 and a \\x03. Only bodies of more than
    `longer_than` characters."""
    match = fts_query(parse_for(index, query).text)
    if not match or not paths:
        return {}
    sql = """
        SELECT n.path, highlight(notes_fts, 1, char(2), char(3)) AS body
        FROM notes_fts
        JOIN notes n ON n.id = notes_fts.rowid
        WHERE n.path IN (SELECT value FROM json_each(?)) AND notes_fts MATCH ?
    """
    # Most notes are short, and marking costs many times what this does.
    long = _longer_than(index, longer_than, paths)
    if not long:
        return {}
    with reading_few(index, long) as conn:
        rows = read_rows(conn, sql, (json.dumps(long), match))
    return {row["path"]: row["body"] for row in rows}


def _longer_than(index: IndexFile, chars: int, paths: list[str]) -> list[str]:
    sql = """
        SELECT n.path
        FROM notes n CROSS JOIN notes_fts f ON f.rowid = n.id
        WHERE n.path IN (SELECT value FROM json_each(?)) AND length(f.body) > ?
    """
    with index.reading() as conn:
        rows = conn.execute(sql, (json.dumps(paths), chars)).fetchall()
    return [row["path"] for row in rows]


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
