"""Which notes a move may have to relink, from the index, so that a rename
reads those and not the whole vault."""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from cerebrum.index.index_file import IndexFile
from cerebrum.index.version import index_is_current
from cerebrum.notes.service import NotesToRead
from cerebrum.notes.wikilinks import name_key

logger = logging.getLogger(__name__)

# FAT dates files to two seconds, the coarsest of the usual file systems.
_COARSEST_CLOCK_SECONDS = 2


def notes_to_relink(index: IndexFile) -> NotesToRead:
    """The `notes_to_read` of `move_note` and `retarget_note_links` for the
    vault that `index` indexes."""

    def narrow(
        vault_root: Path,
        move: tuple[str, str],
        note_paths: Sequence[str],
        pending_moves: Mapping[str, str],
    ) -> Sequence[str]:
        try:
            return _narrow(index, vault_root, move, note_paths, pending_moves)
        except sqlite3.Error:
            # The file has moved already, and an index is a cache: its links
            # are repaired without it.
            logger.exception("The index can't say what to relink; reading every note")
            return note_paths

    return narrow


def _narrow(
    index: IndexFile,
    vault_root: Path,
    move: tuple[str, str],
    note_paths: Sequence[str],
    pending_moves: Mapping[str, str],
) -> Sequence[str]:
    """Those of `note_paths` that the move from `move[0]` to `move[1]` can
    concern: the notes with a markdown link to the old path, those with a
    wikilink naming the old or the new file (a wikilink is resolved among the
    notes of that name only, so no other can change what it reaches), and
    those the index doesn't know as they are now, whose links are unknown. A
    note saved moments ago counts as one: where a file system's clock is
    coarse, a second save can carry the date of the first.

    All of them while the index is first built or brought up to a new version,
    since rows are missing."""
    old_path, new_path = move
    if not index_is_current(index):
        return note_paths
    with index.reading() as conn:
        linking = {
            row["source_path"]
            for row in conn.execute(
                "SELECT source_path FROM links WHERE target_path = ?"
                " UNION SELECT source_path FROM wikilinks WHERE name_key IN (?, ?)",
                (
                    old_path,
                    name_key(PurePosixPath(old_path).stem),
                    name_key(PurePosixPath(new_path).stem),
                ),
            )
        }
        mtimes = {
            row["path"]: row["mtime"]
            for row in conn.execute("SELECT path, mtime FROM notes")
        }

    just_now = time.time() - _COARSEST_CLOCK_SECONDS

    def concerned(path: str) -> bool:
        # A note of the same batch that moved on disk but not yet in the
        # index has its rows, and its file's date, under its old path.
        indexed = pending_moves.get(path, path)
        if indexed in linking:
            return True
        try:
            stat = os.stat(os.path.join(vault_root, path))
        except OSError:
            # Gone, or unreadable: let the relinking say so.
            return True
        return stat.st_mtime != mtimes.get(indexed) or stat.st_mtime >= just_now

    return [path for path in note_paths if concerned(path)]
