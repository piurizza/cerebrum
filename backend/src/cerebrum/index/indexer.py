from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from cerebrum.history import recorder as history
from cerebrum.index import own_moves
from cerebrum.index.db import note_written
from cerebrum.index.index_file import IndexFile
from cerebrum.index.problems import record_problem
from cerebrum.index.properties import write_properties
from cerebrum.index.relinking import notes_to_relink
from cerebrum.index.version import INDEX_VERSION
from cerebrum.notes.late_move import finish_move
from cerebrum.notes.models import ParsedLink, ParsedNote, ParsedWikilink
from cerebrum.notes.parser import (
    InvalidNoteContentError,
    parse_broken_note,
    parse_note,
)
from cerebrum.notes.service import (
    NO_PERMISSION,
    iter_note_paths,
    read_note_text,
    resolve_note_path,
    retarget_note_links,
)
from cerebrum.notes.wikilinks import is_hidden_path, target_name_key
from cerebrum.read_only import VaultFolderMissingError, VaultReadOnlyError

logger = logging.getLogger(__name__)

# How many notes a rescan writes per transaction (KTD8).
_REBUILD_BATCH_SIZE = 200


@dataclass
class _PendingDeletion:
    path: str
    content_hash: str
    deleted_at: float


class PendingRenameCache:
    """Remembers recently-deleted note content hashes for a bounded
    window, so a create arriving in a LATER watcher debounce batch (or
    observed by the periodic backstop rescan) can still be paired as a
    rename with a delete from an EARLIER one -- extending the same-batch
    detection `apply_watch_batch` already does on its own.

    Locked, not "not thread-safe by design": `watch_vault` and
    `_run_backstop_rescan` run as two independent `asyncio.Task`s (see
    `main.py`'s `lifespan`), each dispatching its own `asyncio.to_thread`
    call -- meaning `apply_watch_batch` and `rebuild_index` genuinely CAN
    execute on separate OS threads at the same wall-clock moment; nothing
    serializes the two tasks against each other. An initial
    version of this class wrongly assumed the two callers were
    mutually exclusive and shipped without a lock; code review caught the
    race before it reached production. All five methods below acquire
    `self._lock` for their full body, since `prune`/`pop_unambiguous_match`
    each do a read-then-mutate sequence on `self._entries` that isn't
    safe to interleave with a concurrent mutation from the other thread.

    `retarget=False` (a read-only vault) still pairs renames but never
    relinks them: `_apply_pairs` declines, so each side is indexed as a plain
    delete and create and no note in the vault is rewritten. Carried here
    because this cache is the one object both the watcher and the
    backstop rescan already share.
    """

    def __init__(self, window_seconds: float, *, retarget: bool = True) -> None:
        self._window_seconds = window_seconds
        self.retarget = retarget
        self._entries: list[_PendingDeletion] = []
        self._lock = threading.Lock()

    def add(self, path: str, content_hash: str, now: float) -> None:
        with self._lock:
            self._entries.append(_PendingDeletion(path, content_hash, now))

    def prune(self, now: float) -> None:
        with self._lock:
            self._entries = [
                entry
                for entry in self._entries
                if now - entry.deleted_at <= self._window_seconds
            ]

    def pop_unambiguous_match(self, content_hash: str) -> str | None:
        """Returns and removes the matching pending path, but only if
        exactly one entry shares `content_hash`. Zero or multiple matches
        return `None` and leave the cache unchanged -- ambiguous matches
        are never paired, mirroring `_match_unambiguous_pairs`'s
        same-batch rule applied across time instead of within one batch.
        """
        with self._lock:
            matches = [
                entry for entry in self._entries if entry.content_hash == content_hash
            ]
            if len(matches) != 1:
                return None
            self._entries.remove(matches[0])
            return matches[0].path

    def remove_by_path(self, path: str) -> None:
        """Drops any entry for `path`, regardless of hash or age -- used
        when a path reappears in the vault, so it can never be used as an
        unrelated later arrival's cross-window match source."""
        with self._lock:
            self._entries = [entry for entry in self._entries if entry.path != path]

    def is_empty(self) -> bool:
        with self._lock:
            return not self._entries


def hash_content(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# How often to read a note that is saved again each time.
_READS_OF_A_NOTE = 5


def _dedupe_links(links: list[ParsedLink]) -> list[ParsedLink]:
    seen: set[tuple[str, str | None]] = set()
    deduped: list[ParsedLink] = []
    for link in links:
        key = (link.target_path, link.link_text)
        if key not in seen:
            seen.add(key)
            deduped.append(link)
    return deduped


def _dedupe_wikilinks(wikilinks: list[ParsedWikilink]) -> list[ParsedWikilink]:
    seen: set[tuple[str, str | None]] = set()
    deduped: list[ParsedWikilink] = []
    for link in wikilinks:
        key = (link.target, link.link_text)
        if key not in seen:
            seen.add(key)
            deduped.append(link)
    return deduped


def upsert_note(
    index: IndexFile,
    vault_root: Path,
    path: str,
    raw_content: str | None = None,
) -> None:
    """Reads (or reuses an already-read) `path`, and writes its parsed
    note/links/FTS rows.

    `raw_content`, when supplied, skips the disk read -- for a caller
    that already read the file to compute its content hash for rename
    matching (`rebuild_index`'s cache-aware branch), re-reading here
    would cost a second file read and SHA-256 hash for no reason.

    A hidden note (`.trash/`, `.obsidian/`) is never indexed: its row, if
    any, is removed instead. The write paths (save, move, MCP) call this
    directly rather than through `iter_note_paths`, so this is where a note
    moved into `.trash/` leaves the index. The file is opened through
    `resolve_note_path`, so a symlink resolving outside the vault raises
    `InvalidNotePathError` instead of being read.
    """
    if is_hidden_path(path):
        remove_note(index, path)
        return
    for tries_left in range(_READS_OF_A_NOTE - 1, -1, -1):
        try:
            note = _read_note(vault_root, path, raw_content)
        except FileNotFoundError:
            if tries_left == _READS_OF_A_NOTE - 1:
                raise
            # Deleted meanwhile.
            return
        with index.writing() as conn:
            # Saved again meanwhile, and maybe indexed by that save already: these
            # rows would put the older text back.
            is_old = tries_left > 0 and _changed_since_read(vault_root, note)
            if not is_old:
                _write_note_rows(conn, note)
        if not is_old:
            break
        raw_content = None
    note_written()


@dataclass(frozen=True)
class _ReadNote:
    """A note read from disk and parsed, ready for `_write_note_rows`."""

    path: str
    parsed: ParsedNote
    content_hash: str
    mtime: float
    # The file's size and number when read: with the mtime, how a rescan tells the
    # file changed since (`_stamp`), where a coarse clock gives a save the
    # same mtime.
    size: int
    inode: int
    # Why the note could only be read in part, None when all of it was.
    problem: str | None = None


def _parse(path: str, raw_content: str) -> tuple[ParsedNote, str | None]:
    """The parsed note, and why when only part of it could be read: a note
    with broken frontmatter stays in lists and search, flagged for repair
    (`note_problems`), rather than vanishing without a word."""
    try:
        return parse_note(path, raw_content), None
    except InvalidNoteContentError as exc:
        return parse_broken_note(path, raw_content), str(exc)


def _read_note(
    vault_root: Path, path: str, raw_content: str | None = None
) -> _ReadNote:
    """The file work of indexing a note: read, parse, hash. Takes no lock,
    so a rescan reads a batch while saves still go through. The mtime is
    taken before the read: if the file changes after it, the stored mtime
    is older than the file and the next scan reads it again."""
    file_path = resolve_note_path(vault_root, path)
    stat = file_path.stat()
    problem = None
    if raw_content is None:
        try:
            raw_content = read_note_text(file_path)
        except InvalidNoteContentError as exc:  # not UTF-8
            raw_content = file_path.read_bytes().decode("utf-8", errors="replace")
            problem = str(exc)
    parsed, parse_problem = _parse(path, raw_content)
    return _ReadNote(
        path=path,
        parsed=parsed,
        problem=problem or parse_problem,
        content_hash=hash_content(raw_content),
        mtime=stat.st_mtime,
        size=stat.st_size,
        inode=stat.st_ino,
    )


def _write_note_rows(conn: sqlite3.Connection, note: _ReadNote) -> None:
    """The SQL of indexing a note. The caller is in a `writing`
    block. The search row's rowid is the note's `id` (KTD8), so it is
    replaced by rowid: FTS5 can only find a path by scanning every row.
    `RETURNING` gives the id on the update path too, where
    `cursor.lastrowid` is not set."""
    path, parsed = note.path, note.parsed
    note_id = conn.execute(
        """
        INSERT INTO notes (
            path, title, tags, created, updated, description, content_hash, mtime
        )
        VALUES (
            :path, :title, :tags, :created, :updated, :description,
            :content_hash, :mtime
        )
        ON CONFLICT(path) DO UPDATE SET
            title = excluded.title,
            tags = excluded.tags,
            created = excluded.created,
            updated = excluded.updated,
            description = excluded.description,
            content_hash = excluded.content_hash,
            mtime = excluded.mtime
        RETURNING id
        """,
        {
            "path": path,
            "title": parsed.title,
            "tags": json.dumps(parsed.tags),
            "created": parsed.created.isoformat() if parsed.created else None,
            "updated": parsed.updated.isoformat() if parsed.updated else None,
            "description": parsed.description,
            "content_hash": note.content_hash,
            "mtime": note.mtime,
        },
    ).fetchall()[0][0]

    conn.execute("DELETE FROM links WHERE source_path = ?", (path,))
    conn.execute("DELETE FROM wikilinks WHERE source_path = ?", (path,))
    conn.execute("DELETE FROM notes_fts WHERE rowid = ?", (note_id,))
    conn.execute("DELETE FROM tasks WHERE source_path = ?", (path,))
    conn.executemany(
        "INSERT INTO links (source_path, target_path, link_text) VALUES (?, ?, ?)",
        [
            (path, link.target_path, link.link_text)
            for link in _dedupe_links(parsed.links)
        ],
    )
    conn.executemany(
        "INSERT INTO wikilinks (source_path, target, name_key, link_text) "
        "VALUES (?, ?, ?, ?)",
        [
            (path, link.target, target_name_key(link.target), link.link_text)
            for link in _dedupe_wikilinks(parsed.wikilinks)
        ],
    )
    conn.execute(
        "INSERT INTO notes_fts (rowid, title, body) VALUES (?, ?, ?)",
        (
            note_id,
            _searchable_title(parsed.title, parsed.description),
            parsed.body,
        ),
    )
    conn.executemany(
        "INSERT INTO tasks (source_path, line, checked, text, in_progress, heading,"
        " indent) VALUES (:path, :line, :checked, :text, :in_progress, :heading,"
        " :indent)",
        [{"path": path, **task.model_dump()} for task in parsed.tasks],
    )
    write_properties(conn, path, parsed.metadata)
    if note.problem is None:
        conn.execute("DELETE FROM note_problems WHERE path = ?", (path,))
    else:
        record_problem(conn, path, note.problem)


def _searchable_title(title: str, description: str | None) -> str:
    """What the full-text `title` column holds: the description shares the
    title's weight, so a note is found by either (KTD1)."""
    return f"{title}\n{description}" if description else title


def remove_note(index: IndexFile, path: str) -> None:
    """Drops every row of `path`: its note, links, search row (by the
    note's id), tasks and vector."""
    with index.writing() as conn:
        ids = conn.execute(
            "DELETE FROM notes WHERE path = ? RETURNING id", (path,)
        ).fetchall()
        conn.executemany(
            "DELETE FROM notes_fts WHERE rowid = ?", [(row[0],) for row in ids]
        )
        conn.execute("DELETE FROM links WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM wikilinks WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM tasks WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM properties WHERE source_path = ?", (path,))
        conn.execute("DELETE FROM note_vectors WHERE path = ?", (path,))
        conn.execute("DELETE FROM note_problems WHERE path = ?", (path,))


def move_in_index(
    index: IndexFile,
    vault_root: Path,
    move: tuple[str, str],
    relinked: list[str],
) -> None:
    """The index after `move_note` moved a note from `move[0]` to `move[1]`
    and rewrote links in the notes `relinked`. Never fails: the files are
    already saved, and the index is a rebuildable cache that the next rescan
    corrects (see SPEC.md)."""
    old_path, new_path = move
    try:
        # Someone may have made another note where this one was.
        sync_note_in_index(index, vault_root, old_path)
        for path in (new_path, *relinked):
            upsert_note(index, vault_root, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception("Failed to update index after moving %s to %s", *move)


def sync_note_in_index(index: IndexFile, vault_root: Path, path: str) -> None:
    """Re-read `path` into the index after a write, or drop its rows when
    the file is gone.

    The file (source of truth) is already as it should be. An index-write
    failure here must not turn a successful write into a misleading error
    -- the index is a disposable cache and self-heals on the next startup
    rescan (see SPEC.md) -- so it is logged, not raised."""
    try:
        if (vault_root / path).is_file():
            upsert_note(index, vault_root, path)
        else:
            remove_note(index, path)
            if (vault_root / path).is_file():
                # Made again meanwhile, and maybe indexed before its rows were dropped.
                upsert_note(index, vault_root, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception("Failed to update index for %s after a write", path)


def _saved_since(file: Path, moment: float) -> bool:
    """Whether `file` was written at or after `moment`. A note saved while
    a rescan was still scanning has an index row but is missing from the
    scan result, and must keep that row; a file untouched since, which the
    scan now skips (a hidden or excluded one), loses it."""
    try:
        return file.stat().st_mtime >= moment
    except OSError:
        return False


def rebuild_index(  # pylint: disable=too-many-branches,too-many-locals
    index: IndexFile,
    vault_root: Path,
    pending_renames: PendingRenameCache | None = None,
    *,
    stop: threading.Event | None = None,
) -> None:
    """Full rescan: upsert changed/new notes, drop rows for deleted ones.

    Always safe to call — the index is a disposable cache, never the
    source of truth (see SPEC.md). A single unreadable or malformed note
    is logged and skipped rather than aborting the whole rescan: this
    runs at FastAPI startup, and users hand-edit vault files outside the
    API, so one bad file must not take down the entire app.

    `pending_renames`, when supplied, is consulted for a genuinely new
    (never-before-indexed) path the same way `apply_watch_batch`'s
    new-arrival matching does (R9) -- without this, a backstop tick
    landing between a cross-window rename's delete and create batches
    would index the new path as an ordinary note first, permanently
    defeating pairing for that rename (an already-indexed path is never
    a rename target, R2/R4). Before that, it runs the same
    `_prepare_pending_renames` preamble `apply_watch_batch` does (prune
    expired entries, invalidate any entry for a path that currently
    exists, R3/R8) -- found missing in code review; without it, a
    backstop-only rescan (the exact case R9 exists for) could match an
    already-expired entry, or let a resurrected path's stale entry
    hijack an unrelated later arrival's link retargeting. Omitted, this
    behaves exactly as before this plan -- the startup rescan (which
    runs before any watcher state exists) always calls it this way. An
    already-indexed, merely-*changed* path never consults the cache
    either way -- only a path with no prior row at all is eligible,
    mirroring R4.

    `stop`, when set from another thread, ends the scan early, checked
    between notes (KTD12): a vault removed while it indexes does not wait
    for the whole folder. The index is left as far as it got, which is a
    valid state, and the schema version is not bumped.
    """
    scan_began = time.time()
    with index.reading() as conn:
        schema_version = conn.execute("PRAGMA user_version").fetchone()[0]
        existing_rows = conn.execute("SELECT path, mtime FROM notes").fetchall()
        # A file that could never be opened has no row in `notes`.
        problem_paths = {
            row[0] for row in conn.execute("SELECT path FROM note_problems")
        }
    # A database at a version older than INDEX_VERSION may be
    # missing rows a newer schema derives (the `tasks` table is the first
    # case) for any note whose mtime hasn't changed since it was last
    # indexed -- normally the signal that a note's derived rows are already
    # current, but not true across a schema change that adds a new kind of
    # derived row. Every note is written once to backfill, then the version
    # is bumped so this is a one-time cost.
    needs_schema_backfill = schema_version < INDEX_VERSION
    existing_mtimes = {row["path"]: row["mtime"] for row in existing_rows}

    _finish_moves(index, vault_root, stop)
    current_paths = set(iter_note_paths(vault_root))
    if pending_renames is not None:
        _prepare_pending_renames(pending_renames, current_paths, time.monotonic())

    for path in problem_paths | existing_mtimes.keys():
        if stop is not None and stop.is_set():
            return
        if path not in current_paths and not _saved_since(
            vault_root / path, scan_began
        ):
            try:
                remove_note(index, path)
            except Exception:  # noqa: BLE001 -- one bad row must not abort the rescan
                logger.exception("Failed to remove stale index entry for %s", path)

    # Notes are read and parsed with no lock held, then written
    # `_REBUILD_BATCH_SIZE` at a time in one transaction, the lock released
    # between batches so saves and reads go through (KTD8).
    #
    # A note that fails during a backfill is marked for a retry
    # (`_retry_later`): the next rescan reads it again by the ordinary
    # mtime check, and the version is bumped all the same, so one bad note
    # doesn't rewrite the whole vault at every rescan. Only a note that
    # can't be marked holds the version back, since an unchanged mtime
    # would otherwise hide its gap for good.
    batch: list[_ReadNote] = []
    unmarked = False
    renamed: set[str] = set()
    if pending_renames is not None and not pending_renames.is_empty():
        arrivals = _hash_new_arrivals(
            vault_root, current_paths - existing_mtimes.keys()
        )
        pairs = _match_cross_window_arrivals(arrivals, pending_renames)
        renamed = _apply_pairs(
            index, vault_root, pairs, retarget=pending_renames.retarget
        )
    for path in current_paths - renamed:
        if stop is not None and stop.is_set():
            return
        try:
            mtime = (vault_root / path).stat().st_mtime
            if not needs_schema_backfill and existing_mtimes.get(path) == mtime:
                continue
            batch.append(_read_note(vault_root, path))
        except PermissionError:
            unmarked = not _mark_unreadable(index, path) or unmarked
        except Exception:  # noqa: BLE001 -- one bad note must not abort the rescan
            logger.exception("Failed to index note %s; skipping", path)
            unmarked = not _retry_later(index, path) or unmarked
        if len(batch) >= _REBUILD_BATCH_SIZE:
            unmarked = _write_batch(index, vault_root, batch) or unmarked
            batch = []
    unmarked = _write_batch(index, vault_root, batch) or unmarked

    if needs_schema_backfill and not unmarked:
        with index.writing() as conn:
            conn.execute(f"PRAGMA user_version = {INDEX_VERSION}")


def _retry_later(index: IndexFile, path: str) -> bool:
    """Marks `path`'s note row so the next rescan reads the note again,
    and returns whether that worked. A note that failed to index keeps
    its row from before (it stays listed), but with an mtime no file has,
    so the mtime check doesn't skip it. A note with no row is read again
    anyway."""
    try:
        with index.writing() as conn:
            conn.execute("UPDATE notes SET mtime = -1 WHERE path = ?", (path,))
    except Exception:  # noqa: BLE001 -- reported to the caller
        logger.exception("Failed to mark note %s for the next rescan", path)
        return False
    return True


def _mark_unreadable(index: IndexFile, path: str) -> bool:
    """`_retry_later` for a file the server may not open, listed for repair."""
    try:
        with index.writing() as conn:
            record_problem(conn, path, NO_PERMISSION)
    except Exception:  # noqa: BLE001 -- the retry below still applies
        logger.exception("Failed to record that note %s can't be read", path)
    return _retry_later(index, path)


def _write_batch(index: IndexFile, vault_root: Path, batch: list[_ReadNote]) -> bool:
    """Writes a rescan's batch of read notes in one transaction, and
    returns whether a note failed and could not be marked for a retry
    (`_retry_later`).

    A note whose file changed since it was read -- a save landing while
    the scan read the batch -- is not written from the stale read: it is
    read again and upserted on its own afterwards, so the save's content
    stays. A batch whose transaction fails is written again one note per
    transaction, so one bad note costs only itself."""
    if not batch:
        return False
    changed: list[str] = []
    try:
        with index.writing() as conn:
            for note in batch:
                if _changed_since_read(vault_root, note):
                    changed.append(note.path)
                    continue
                _write_note_rows(conn, note)
    except Exception:  # noqa: BLE001 -- retried note by note below
        logger.exception("Failed to write a batch of notes; retrying one by one")
        return _write_taking_turns(index, vault_root, batch)
    note_written()
    return _index_again(index, vault_root, changed)


def _write_taking_turns(
    index: IndexFile, vault_root: Path, batch: list[_ReadNote]
) -> bool:
    """`_write_batch`'s fallback: each note in its own transaction."""
    unmarked = False
    changed: list[str] = []
    for note in batch:
        try:
            # Checked under the lock, as `_write_batch` does: a save landing
            # between the check and the write would be overwritten.
            with index.writing() as conn:
                if _changed_since_read(vault_root, note):
                    changed.append(note.path)
                    continue
                _write_note_rows(conn, note)
        except Exception:  # noqa: BLE001 -- one bad note must not abort the rescan
            logger.exception("Failed to index note %s; skipping", note.path)
            unmarked = not _retry_later(index, note.path) or unmarked
    note_written()
    return _index_again(index, vault_root, changed) or unmarked


def _index_again(index: IndexFile, vault_root: Path, paths: list[str]) -> bool:
    """Indexes again the notes saved or removed since a rescan read them,
    from the file as it is now, and returns whether one failed and could
    not be marked for a retry."""
    unmarked = False
    for path in paths:
        try:
            if (vault_root / path).is_file():
                upsert_note(index, vault_root, path)
            else:
                remove_note(index, path)
        except Exception:  # noqa: BLE001 -- one bad note must not abort the rescan
            logger.exception("Failed to index note %s; skipping", path)
            unmarked = not _retry_later(index, path) or unmarked
    return unmarked


def _stamp(file: Path) -> tuple[float, int, int] | None:
    """The file's mtime, size and number, or None when it is gone. A save makes a
    new file, with a number of its own."""
    try:
        stat = file.stat()
    except OSError:
        return None
    return stat.st_mtime, stat.st_size, stat.st_ino


def _changed_since_read(vault_root: Path, note: _ReadNote) -> bool:
    """Whether `note`'s file was saved, or removed, after it was read."""
    return _stamp(vault_root / note.path) != (note.mtime, note.size, note.inode)


def _match_unambiguous_pairs(
    old_hashes: dict[str, str], new_hashes: dict[str, str]
) -> list[tuple[str, str]]:
    """Pair `gone` paths with `new-arrival` paths that share a content
    hash, but only when the hash is unambiguous on both sides (R3):
    exactly one deleted candidate and exactly one new-arrival candidate
    share it. A hash shared by more than one candidate on either side is
    excluded entirely -- every path sharing it falls back to independent
    delete/create handling.
    """
    by_old_hash: dict[str, list[str]] = {}
    for path, content_hash in old_hashes.items():
        by_old_hash.setdefault(content_hash, []).append(path)

    by_new_hash: dict[str, list[str]] = {}
    for path, content_hash in new_hashes.items():
        by_new_hash.setdefault(content_hash, []).append(path)

    pairs: list[tuple[str, str]] = []
    for content_hash, old_paths in by_old_hash.items():
        new_paths = by_new_hash.get(content_hash)
        if len(old_paths) == 1 and new_paths is not None and len(new_paths) == 1:
            pairs.append((old_paths[0], new_paths[0]))
    return pairs


def _fetch_content_hashes(index: IndexFile, paths: set[str]) -> dict[str, str]:
    if not paths:
        return {}
    placeholders = ",".join("?" * len(paths))
    with index.reading() as conn:
        rows = conn.execute(
            f"SELECT path, content_hash FROM notes WHERE path IN ({placeholders})",
            tuple(paths),
        ).fetchall()
    return {row["path"]: row["content_hash"] for row in rows}


def _guarded_remove(index: IndexFile, path: str) -> None:
    """Runs `remove_note` for one path, containing any failure (transient
    races like a concurrent delete, same as `rebuild_index`'s per-note
    containment, but also a malformed note or a DB error) so one bad file
    never aborts the rest of the batch.
    """
    try:
        remove_note(index, path)
    except Exception:  # noqa: BLE001 -- one bad file must not abort the batch
        logger.exception("skipping change for %s", path)


def _is_indexed(index: IndexFile, vault_root: Path, path: str) -> bool:
    """Whether the index has `path` as the file is now. The watcher also sees
    the notes saved here, which are indexed when they are saved, and would
    index each a second time. The time is read before the text, as in
    `_read_note`; whatever goes wrong is left to `_guarded_upsert`."""
    try:
        # With the lock: a row that another thread is writing may yet be undone.
        with index.reading() as conn:
            row = conn.execute(
                "SELECT content_hash, mtime FROM notes WHERE path = ? AND NOT EXISTS"
                " (SELECT 1 FROM note_problems WHERE note_problems.path = notes.path)",
                (path,),
            ).fetchone()
        if row is None:
            return False
        file = resolve_note_path(vault_root, path)
        same_time = file.stat().st_mtime == row[1]
        return same_time and hash_content(read_note_text(file)) == str(row[0])
    except Exception:  # noqa: BLE001 -- one bad file must not abort the batch
        return False


def _guarded_upsert(index: IndexFile, vault_root: Path, path: str) -> None:
    """Runs `upsert_note` for one path, containing any failure -- not just
    the transient-race `FileNotFoundError`/`PermissionError` the watcher
    loop tolerates, but also `InvalidNoteContentError` (malformed
    frontmatter is a normal user-triggerable condition, not rare) and any
    other unexpected error -- so one bad file never aborts the rest of the
    batch or kills the whole watcher task, mirroring `rebuild_index`'s
    broad per-note containment.
    """
    try:
        upsert_note(index, vault_root, path)
    except PermissionError:
        _mark_unreadable(index, path)
    except Exception:  # noqa: BLE001 -- one bad file must not abort the batch
        if not (vault_root / path).exists():
            # Moved or deleted since: the change after this one says where to.
            _guarded_remove(index, path)
            return
        logger.exception("skipping change for %s", path)


def _hash_new_arrivals(vault_root: Path, new_arrivals: set[str]) -> dict[str, str]:
    new_hashes: dict[str, str] = {}
    for path in new_arrivals:
        try:
            new_hashes[path] = hash_content(
                read_note_text(resolve_note_path(vault_root, path))
            )
        except (InvalidNoteContentError, PermissionError):
            continue  # indexing it, next, says what is wrong
        except Exception:  # noqa: BLE001 -- one bad file must not abort the batch
            logger.exception("skipping rename-hash read for %s", path)
    return new_hashes


def _apply_retarget(
    index: IndexFile,
    vault_root: Path,
    pair: tuple[str, str],
    pending_moves: dict[str, str],
) -> bool:
    """Calls `retarget_note_links(old_path, new_path)` for `pair` (with
    `pending_moves`, see `_apply_pairs`) and, on success,
    indexes `new_path` and every retargeted note as independent,
    individually-guarded operations (R7); on failure, logs and leaves the
    caller to fall back to independent delete/create handling.

    `old_path`'s row is removed too; a deletion seen in an earlier batch
    removed it then, and this changes nothing.

    Returns whether the pair was applied.
    """
    old_path, new_path = pair
    try:
        with history.change(vault_root, "move", None, "outside"):
            _, retargeted = retarget_note_links(
                vault_root, old_path, new_path, pending_moves, notes_to_relink(index)
            )
    except Exception as exc:  # noqa: BLE001 -- pair falls back to independent ops
        logger.warning(
            "failed to retarget links for rename %s -> %s; falling back to "
            "independent delete/create: %s",
            old_path,
            new_path,
            exc,
        )
        return False

    _guarded_remove(index, old_path)
    _guarded_upsert(index, vault_root, new_path)
    for retargeted_path in retargeted:
        _guarded_upsert(index, vault_root, retargeted_path)
    return True


def _finish_moves(
    index: IndexFile, vault_root: Path, stop: threading.Event | None
) -> None:
    """The rest of the moves made here whose process died meanwhile."""
    for move in own_moves.unfinished(index):
        try:
            with history.change(vault_root, "move", None, "outside"):
                relinked = finish_move(vault_root, *move, notes_to_relink(index), stop)
        except (VaultReadOnlyError, VaultFolderMissingError):
            return
        except Exception:  # noqa: BLE001 -- the scan goes on, and the next one tries again
            logger.exception("can't finish the move %s -> %s", *move)
            continue
        for path in relinked:
            _guarded_upsert(index, vault_root, path)
        if stop is not None and stop.is_set():
            return
        own_moves.finished(index, move)
        logger.info("finished the move %s -> %s: %d notes", *move, len(relinked))


def _relinking_declined(pair: tuple[str, str]) -> bool:
    """A read-only vault's rename (`PendingRenameCache(retarget=False)`):
    log it and report it as not applied, so the caller indexes the pair as
    a plain delete and create and no note is rewritten."""
    logger.info("vault is read-only; indexing rename %s -> %s without relinking", *pair)
    return False


def _apply_pairs(
    index: IndexFile,
    vault_root: Path,
    pairs: list[tuple[str, str]],
    *,
    retarget: bool,
) -> set[str]:
    """Applies each confirmed rename pair via `_apply_retarget`.

    The pairs are applied one at a time, each treating the later ones as
    not moved yet -- every file of a renamed folder is already at its new
    path on disk, and without this, links would be resolved in a vault no
    single step of the move ever produced. So every pair that is known
    together, whichever batch saw its deletion, goes in one call. A move made
    here is none of them: its links are done (`own_moves`).

    Returns the new paths of the pairs that were applied as renames, so the
    caller can exclude them from independent handling.
    """
    applied: set[str] = set()
    pairs = [pair for pair in pairs if not own_moves.is_own(index, pair)]
    for number, pair in enumerate(pairs, start=1):
        if not retarget:
            _relinking_declined(pair)
            continue
        pending = {later_new: later_old for later_old, later_new in pairs[number:]}
        if _apply_retarget(index, vault_root, pair, pending):
            applied.add(pair[1])
    return applied


@dataclass
class _BatchClassification:
    gone: set[str]
    present: set[str]
    old_hashes: dict[str, str]
    new_hashes: dict[str, str]


def _prepare_pending_renames(
    pending_renames: PendingRenameCache, present_paths: set[str], now: float
) -> None:
    """Shared preamble both `apply_watch_batch` and `rebuild_index` must
    run before consulting `pending_renames` for a match: prune entries
    older than the configured window (R3), then invalidate any entry for
    a path that currently exists (R8) -- a path that reappeared in the
    vault can never remain eligible as an unrelated later arrival's
    cross-window match source, whether or not its new content happens to
    match its own old hash.

    Originally only `apply_watch_batch` ran this (via its own `.prune()`
    call plus `_classify_batch`'s R8 loop); `rebuild_index`'s cache-aware
    branch consulted the cache without either step, found in code review
    -- an unpruned entry could match past its window, and an uninvalidated
    resurrected path's stale entry could hijack an unrelated later
    arrival's link retargeting.
    """
    pending_renames.prune(now)
    for path in present_paths:
        pending_renames.remove_by_path(path)


def _classify_batch(
    index: IndexFile,
    vault_root: Path,
    rel_paths: set[str],
    pending_renames: PendingRenameCache,
    now: float,
) -> _BatchClassification:
    """Splits `rel_paths` into `gone`/`present`, runs
    `_prepare_pending_renames` for this batch's `present` set, and
    computes the content hashes same-batch and cross-window pairing both
    need.
    """
    gone = {path for path in rel_paths if not (vault_root / path).exists()}
    present = rel_paths - gone

    _prepare_pending_renames(pending_renames, present, now)

    # One query covers both lookups this classification needs: `gone`'s
    # stored hashes (to find deleted notes worth pairing) and which
    # `present` paths are already indexed (to exclude ordinary content
    # edits from the "new arrival" candidate set, per R4) -- `gone` and
    # `present` partition `rel_paths`, so a single IN(...) over the whole
    # set replaces what would otherwise be two near-identical round-trips.
    indexed_hashes = _fetch_content_hashes(index, rel_paths)
    old_hashes = {path: h for path, h in indexed_hashes.items() if path in gone}
    new_arrivals = present - indexed_hashes.keys()
    # Hashing reads and hashes each new file's full content -- skip that
    # work only when nothing was deleted this batch AND the cache holds
    # nothing from an earlier batch, since neither same-batch nor
    # cross-window pairing can produce a match without one of those.
    new_hashes = (
        _hash_new_arrivals(vault_root, new_arrivals)
        if old_hashes or not pending_renames.is_empty()
        else {}
    )
    return _BatchClassification(gone, present, old_hashes, new_hashes)


def _match_cross_window_arrivals(
    new_hashes: dict[str, str], pending_renames: PendingRenameCache
) -> list[tuple[str, str]]:
    """The (old, new) pairs of arrivals whose deletion an earlier batch
    saw, taken out of `pending_renames`. A hash shared by more than one of
    the arrivals is skipped entirely (KTD2 step 6), mirroring
    `_match_unambiguous_pairs`'s two-sided grouping; the cache's own
    ambiguity rule (KTD1) applies too. A matched entry is not restored if
    its move then fails, so the failure isn't retried at every rescan."""
    hash_counts = Counter(new_hashes.values())
    pairs = []
    for path, content_hash in new_hashes.items():
        if hash_counts[content_hash] != 1:
            continue
        old_path = pending_renames.pop_unambiguous_match(content_hash)
        if old_path is not None:
            pairs.append((old_path, path))
    return pairs


def apply_watch_batch(
    index: IndexFile,
    vault_root: Path,
    rel_paths: set[str],
    pending_renames: PendingRenameCache,
) -> None:
    """Classify one watcher debounce batch's changed paths into confirmed
    renames vs. plain deletes/upserts, and apply the right index action
    for each.

    A delete+create pair in the same batch whose content is byte-identical
    (matching SHA-256 `content_hash`) is treated as a rename: other notes'
    links to the old path are repointed via `retarget_note_links` before
    the index is updated, so an external `mv` doesn't break incoming
    links. Pairing only fires when unambiguous (R3) -- a hash shared by
    more than one deleted or new-arrival path falls back to independent
    delete/create handling for every path sharing it. A path that already
    has an index row is never treated as a rename target (R4), even if
    its new content coincidentally matches a just-deleted note's hash --
    only genuinely new, previously-untracked paths qualify as the "new"
    side of a pair.

    A delete and create landing in DIFFERENT batches still pair, as long
    as they fall within `pending_renames`'s configured window (R1): an
    unpaired `gone` path's hash is remembered via `pending_renames.add`,
    and a later batch's unpaired new-arrival paths are checked against it
    via `_match_cross_window_arrivals` before falling back to an ordinary
    upsert -- but only when a new-arrival hash is unique within *this*
    batch too (R2), mirroring `_match_unambiguous_pairs`'s two-sided
    grouping rather than a naive per-path lookup. A path that reappears
    in the vault invalidates its own pending entry first (R8), so it can
    never be used as an unrelated later arrival's match source.

    Every per-path/per-pair operation is individually contained (mirrors
    `rebuild_index`'s and `watch_vault`'s log-and-continue pattern), so
    one bad file, and a failed rename link-repointing (R7), never abort
    the rest of the batch.
    """
    now = time.monotonic()
    batch = _classify_batch(index, vault_root, rel_paths, pending_renames, now)

    pairs = _match_unambiguous_pairs(batch.old_hashes, batch.new_hashes)
    # Cross-window matching runs against `pending_renames` as it stood
    # BEFORE this batch's own unpaired `gone` paths are added below: it is
    # for a LATER batch observing an EARLIER one's leftover entry, never
    # this batch's own.
    paired = {new for _, new in pairs}
    pairs += _match_cross_window_arrivals(
        {path: h for path, h in batch.new_hashes.items() if path not in paired},
        pending_renames,
    )
    applied = _apply_pairs(index, vault_root, pairs, retarget=pending_renames.retarget)
    paired_old = {old for old, new in pairs if new in applied}

    for path in batch.gone - paired_old:
        gone_hash = batch.old_hashes.get(path)
        if gone_hash is not None:
            pending_renames.add(path, gone_hash, now)
        _guarded_remove(index, path)

    for path in batch.present - applied:
        if not _is_indexed(index, vault_root, path):
            _guarded_upsert(index, vault_root, path)
