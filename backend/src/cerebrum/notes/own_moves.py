"""The moves of notes made here in the last minutes. The watcher sees them on
disk too, and would relink a note a second time: its own links would then be
rewritten as if it still were in its old folder, and break."""

from __future__ import annotations

import threading
import time
from pathlib import Path

# Longer than the watcher takes to see a move, and to pair a file that came with
# one that went (`WATCHER_RENAME_PAIRING_WINDOW_SECONDS`).
_REMEMBERED = 600.0

_moves: dict[tuple[Path, Path], float] = {}
_lock = threading.Lock()


def remember(old: Path, new: Path) -> None:
    """Call it before the file moves."""
    now = time.monotonic()
    with _lock:
        for move in [move for move, at in _moves.items() if now - at > _REMEMBERED]:
            del _moves[move]
        # Back again is another move, that a program may make.
        _moves.pop((new, old), None)
        _moves[(old, new)] = now


def forget(old: Path, new: Path) -> None:
    """The move wasn't made, or has been undone."""
    with _lock:
        _moves.pop((old, new), None)


def is_own(old: Path, new: Path) -> bool:
    with _lock:
        at = _moves.get((old, new))
    if at is not None and time.monotonic() - at <= _REMEMBERED:
        return True
    # Another program's. When it only took a move of ours back, a later one like
    # ours isn't ours.
    forget(old=new, new=old)
    return False
