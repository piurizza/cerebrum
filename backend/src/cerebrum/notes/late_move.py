"""Finishing the move of a note whose process died on the way."""

from __future__ import annotations

import itertools
import os
import threading
from dataclasses import replace
from pathlib import Path

from cerebrum.notes.service import NotesToRead, iter_note_paths, relink_notes
from cerebrum.notes.wikilinks import NoteMove
from cerebrum.read_only import ensure_vault_writable


def finish_move(
    vault_root: Path,
    old_path: str,
    new_path: str,
    notes_to_read: NotesToRead,
    stop: threading.Event | None = None,
) -> list[str]:
    """What `move_note` had left to do when its process died: repoint the links of
    other notes that still lead to `old_path`. Gives those it changed; none when a
    note is there again, or none at `new_path`. `stop` ends it early."""
    ensure_vault_writable(vault_root)
    old, new = (vault_root / path for path in (old_path, new_path))
    if os.path.lexists(old) or not new.is_file():
        return []
    paths = list(iter_note_paths(vault_root))
    move = replace(NoteMove.from_paths_after(old_path, new_path, paths), late=True)
    to_read = notes_to_read(vault_root, (old_path, new_path), paths, {})
    until_stopped = itertools.takewhile(
        lambda _: stop is None or not stop.is_set(), to_read
    )
    return relink_notes(vault_root, move, until_stopped)
