from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from watchfiles import BaseFilter, Change, awatch

from cerebrum.background import run_to_end
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import PendingRenameCache, apply_watch_batch
from cerebrum.notes.wikilinks import is_hidden_path
from cerebrum.settings import Settings

logger = logging.getLogger(__name__)

# After a failure, twice as long after each one that follows without a change seen.
_PAUSE_SECONDS = 1
_LONGEST_PAUSE_SECONDS = 300


class VaultFilter(BaseFilter):
    """Restricts watched changes to vault notes.

    Mirrors `notes/service.py`'s `iter_note_paths` rule (only `.md` files,
    nothing hidden) but applied at the `watch_filter` level -- hidden
    folders like `.cerebrum/` and `.git/` are still watched at the OS level
    (see KTD8), just filtered out of the events `awatch` yields. Only the
    part of the path inside `vault_root` is checked, so a vault that itself
    lives under a hidden folder (`~/.local/share/...`) still works.
    """

    def __init__(self, vault_root: Path) -> None:
        super().__init__()
        self._vault_root = vault_root.resolve()

    def __call__(self, change: Change, path: str) -> bool:
        try:
            relative = Path(path).relative_to(self._vault_root).as_posix()
        except ValueError:
            return False
        return path.endswith(".md") and not is_hidden_path(relative)


async def watch_vault(
    index: IndexFile,
    vault_root: Path,
    settings: Settings,
    stop_event: asyncio.Event,
    pending_renames: PendingRenameCache | None = None,
) -> None:
    """Watch `vault_root` for `.md` changes and keep the index in sync.

    Runs until `stop_event` is set or the enclosing task is cancelled --
    both are let to propagate normally. A vault root that is removed or
    inaccessible is logged and causes this coroutine to return rather than
    raise, so a supervising task can treat a finished watcher task as
    "stopped", not "crashed". After any other error it begins again.

    `pending_renames` should be the SAME instance passed to the periodic
    backstop rescan (see `main.py`'s lifespan) -- sharing it is what lets
    a rename detected across separate debounce batches also survive a
    backstop tick landing between them (R9). When not supplied (e.g. a
    test exercising this function in isolation), a fresh instance is
    constructed here; nothing outside this call observes the difference.
    """
    if pending_renames is None:
        pending_renames = PendingRenameCache(
            settings.watcher_rename_pairing_window_seconds,
            retarget=not settings.cerebrum_vault_read_only,
        )
    # `awatch()` always yields absolute paths regardless of the watch root
    # given to it. `vault_root` defaults to a relative path (see
    # Settings.cerebrum_vault_path), and computing a relative path from an
    # absolute one against a non-resolved relative root raises
    # `ValueError` -- mirrors `notes/service.py`'s `resolve_note_path`.
    vault_root = vault_root.resolve()

    pause = _PAUSE_SECONDS
    while not stop_event.is_set():
        try:
            async for changes in awatch(
                vault_root,
                watch_filter=VaultFilter(vault_root),
                debounce=settings.watcher_debounce_ms,
                poll_delay_ms=settings.watcher_poll_interval_ms,
                stop_event=stop_event,
                # The third try and later ones: a FOLDER whose name isn't UTF-8
                # fails every start, except when the vault is polled.
                force_polling=True if pause > 2 * _PAUSE_SECONDS else None,
            ):
                pause = _PAUSE_SECONDS
                # `changes` is a set, not chronologically ordered -- a rapid
                # delete-then-recreate (or vice versa) of the same path within
                # one debounce window can yield both a `deleted` and an
                # `added`/`modified` entry for it. Trusting each entry's own
                # `Change` value could apply them out of order and leave a
                # wrong index row until the next backstop rescan. Instead,
                # collapse to one decisive action per distinct path, based on
                # whether the file actually exists right now.
                rel_paths = {
                    Path(abs_path).relative_to(vault_root).as_posix()
                    for _, abs_path in changes
                }
                # `apply_watch_batch` (index/indexer.py) classifies the whole
                # batch at once: a delete+create pair sharing a content hash --
                # in this batch, or an earlier one within pending_renames's
                # window -- is treated as a rename (repointing other notes'
                # links), everything else is applied as independent
                # deletes/upserts. It contains its own per-path/per-pair
                # errors (transient races included), mirroring the containment
                # this loop used to do itself.
                await run_to_end(
                    apply_watch_batch, index, vault_root, rel_paths, pending_renames
                )
            return  # `stop_event`
        except OSError as exc:
            # Also FileNotFoundError/PermissionError raised by awatch() itself
            # (vault root removed/inaccessible), or an inotify watch-limit error.
            logger.warning("vault watcher stopped: %s", exc)
            return
        # In a group when it comes from a thread of `awatch()`. Mostly a file whose
        # name isn't UTF-8, which must not end the watching of all the others.
        except Exception as exc:  # noqa: BLE001 -- see above
            logger.warning(
                "vault watcher starts again in %d s, and the next rescan finds what "
                "it missed: %s",
                pause,
                "; ".join(map(str, _causes(exc))),
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), pause)
            pause = min(pause * 2, _LONGEST_PAUSE_SECONDS)


def _causes(exc: Exception) -> list[Exception]:
    if isinstance(exc, ExceptionGroup):
        return [cause for one in exc.exceptions for cause in _causes(one)]
    return [exc]
