"""The background task that finds what other programs changed, and drops
versions past the retention."""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import threading
import time
from pathlib import Path

from fastapi import FastAPI

from cerebrum.accounts.vault_access import rule_key
from cerebrum.background import run_to_end
from cerebrum.database.pool import Pool
from cerebrum.history import recorder
from cerebrum.history.copy_file import FILE_NAME
from cerebrum.history.versions import Change, VaultHistory
from cerebrum.notes.file_lock import file_lock
from cerebrum.notes.service import iter_note_paths
from cerebrum.settings import VaultConfig, get_settings

logger = logging.getLogger(__name__)

ROUND_SECONDS = 1
FORGET_INTERVAL_SECONDS = 24 * 60 * 60
# After a failure, so that a lasting problem doesn't fill the log.
RETRY_SECONDS = 60
# A file this fresh can change again without its times showing it.
_SETTLED_NANOSECONDS = 2_000_000_000


def start_history(config: VaultConfig, pool: Pool) -> None:
    """Record the changes to this vault, if its settings say so."""
    if config.history and not config.read_only and config.root.is_dir():
        recorder.attach(config.root, rule_key(config), pool, old_history_file(config))


def old_history_file(config: VaultConfig) -> Path:
    """Where 0.9 and 0.10 kept the vault's history: beside its index."""
    folder = config.index_path.with_name(f"{config.index_path.name}-history")
    return folder / FILE_NAME


class Scan:
    """Finds what changed in a vault without Cerebrum."""

    def __init__(self) -> None:
        # What each file looked like when it was last read.
        self._seen: dict[str, tuple[int, ...]] = {}

    def run(self, history: VaultHistory, stop: threading.Event | None = None) -> None:
        """`stop`, set by another thread, ends it early: the next one goes on."""
        change = recorder.outside("edit")
        files: set[str] = set()
        for path in iter_note_paths(history.root):
            if stop is not None and stop.is_set():
                return
            if self._look(history, change, path):
                files.add(path)
        for path in history.paths():
            if stop is not None and stop.is_set():
                return
            if path not in files:
                self._look_for_missing(history, change, path)

    def _look(self, history: VaultHistory, change: Change, path: str) -> bool:
        """Record the note at `path` when it is not as the history knows it.
        False when no file is there, or a link: the note it leads to is listed
        itself."""
        file = history.root / path
        try:
            now = file.lstat()
            if not _is_file(file, now, history.root):
                return False
            if self._seen.get(path) == _look_of(now):
                return True
            # Under the lock no save is half noted.
            with file_lock(file):
                now = file.lstat()
                if not _is_file(file, now, history.root):
                    return False
                content = file.read_bytes()
                if not history.is_newest(path, content):
                    history.record(change, [(path, content)])
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as exc:
            logger.warning("the history could not read %s: %s", file, exc)
            return True
        age = time.time_ns() - max(now.st_mtime_ns, now.st_ctime_ns)
        if age > _SETTLED_NANOSECONDS:
            self._seen[path] = _look_of(now)
        return True

    def _look_for_missing(
        self, history: VaultHistory, change: Change, path: str
    ) -> None:
        """Record that the note at `path`, which the vault doesn't list, is
        gone, unless it only can't be read."""
        file = history.root / path
        self._seen.pop(path, None)
        with file_lock(file):
            try:
                is_there = (
                    _is_file(file, file.lstat(), history.root)
                    # Where case doesn't count, it may be there as `Plan.md`.
                    and file.name in os.listdir(file.parent)
                )
            except (FileNotFoundError, NotADirectoryError):
                is_there = False
            except OSError as exc:
                logger.warning("the history could not read %s: %s", file, exc)
                return
            if not is_there:
                history.record(change, [(path, None)])


def _is_file(file: Path, status: os.stat_result, root: Path) -> bool:
    """Whether it is a file, neither a link nor in a folder that is one."""
    return stat.S_ISREG(status.st_mode) and (
        file.parent == root or file.parent.resolve() == file.parent
    )


def _look_of(status: os.stat_result) -> tuple[int, ...]:
    return (status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


class Rounds:
    """When each vault is next due for what."""

    def __init__(self) -> None:
        self._start_over(None)

    def _start_over(self, history: VaultHistory | None) -> None:
        # pylint: disable=attribute-defined-outside-init
        self.history = history
        self.scan = Scan()
        self.next_scan = self.next_forget = self.paused = 0.0

    def is_due(self, now: float, history: VaultHistory) -> bool:
        if history is not self.history:
            self._start_over(history)
        return now >= max(self.paused, min(self.next_scan, self.next_forget))

    def run(self, now: float, history: VaultHistory, stop: threading.Event) -> None:
        settings = get_settings()
        try:
            if now >= self.next_scan and history.root.is_dir():
                self.next_scan = now + settings.watcher_backstop_interval_seconds
                self.scan.run(history, stop)
            if now >= self.next_forget:
                days = settings.cerebrum_history_retention_days
                if days and history.forget_before(
                    int(time.time()) - days * 86_400, stop
                ):
                    logger.info("dropped versions older than %d days", days)
                self.next_forget = now + FORGET_INTERVAL_SECONDS
        except Exception as exc:  # noqa: BLE001 -- the other vaults still have theirs
            self.paused = now + RETRY_SECONDS
            logger.warning("history of %s: %s; trying again", history.root, exc)


async def run_history(app: FastAPI) -> None:
    """Until cancelled. Only the process with the `duties.py` looks for changes."""
    rounds: dict[str, Rounds] = {}
    while True:
        await asyncio.sleep(ROUND_SECONDS)
        for name, runtime in list(app.state.vaults.items()):
            if runtime.is_over or not runtime.available:
                continue
            history = recorder.history_of(runtime.config.root)
            if history is None:
                # Its folder may have been missing until now.
                start_history(runtime.config, app.state.database)
                continue
            if not app.state.duties.mine:
                continue
            mine = rounds.setdefault(name, Rounds())
            now = time.monotonic()
            if mine.is_due(now, history):
                await _stoppable(mine, now, history)


async def _stoppable(rounds: Rounds, now: float, history: VaultHistory) -> None:
    """A round that ends early when the server stops: the first look at a large
    vault takes longer than Docker waits."""
    stop = threading.Event()
    running = asyncio.ensure_future(run_to_end(rounds.run, now, history, stop))
    try:
        await asyncio.shield(running)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait([running])
        raise


def stop_history(app: FastAPI) -> None:
    for runtime in app.state.vaults.values():
        recorder.detach(runtime.config.root)
