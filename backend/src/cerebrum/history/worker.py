"""The background task that turns saves into commits, finds what other
programs changed, and drops versions past the retention."""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import time
from pathlib import Path

from fastapi import FastAPI

from cerebrum.background import run_to_end
from cerebrum.history import recorder
from cerebrum.history.journal import Change
from cerebrum.history.recorder import BATCH_BYTES, VaultHistory
from cerebrum.notes.file_lock import file_lock
from cerebrum.notes.service import iter_note_paths
from cerebrum.settings import VaultConfig, get_settings

logger = logging.getLogger(__name__)

COMMIT_INTERVAL_SECONDS = 1
TIDY_INTERVAL_SECONDS = 60 * 60
FORGET_INTERVAL_SECONDS = 24 * 60 * 60
# After git failed, so that a lasting problem doesn't fill the log.
RETRY_SECONDS = 60
# A file this fresh can change again without its times showing it.
_SETTLED_NANOSECONDS = 2_000_000_000


def start_history(config: VaultConfig) -> None:
    """Record the changes to this vault, if its settings say so."""
    if config.history and not config.read_only and config.root.is_dir():
        recorder.attach(config.root, history_folder(config))


def history_folder(config: VaultConfig) -> Path:
    """Beside the vault's index, which no two vaults share."""
    return config.index_path.with_name(f"{config.index_path.name}-history")


class Scan:
    """Finds what changed in a vault without Cerebrum."""

    def __init__(self) -> None:
        # What each file looked like when it was last read.
        self._seen: dict[str, tuple[int, ...]] = {}

    def run(self, history: VaultHistory) -> None:
        change = recorder.outside("edit")
        size = 0
        files: set[str] = set()
        for path in iter_note_paths(history.root):
            read = self._look(history, change, path)
            if read is None:
                continue  # a link; the note it leads to is listed itself
            files.add(path)
            size += read
            if size > BATCH_BYTES:
                history.commit()
                change, size = recorder.outside("edit"), 0
        for path in history.paths():
            if path not in files:
                self._look_for_missing(history, change, path)

    def _look(self, history: VaultHistory, change: Change, path: str) -> int | None:
        """Record the note at `path` when it is not as the history knows it.
        Returns the bytes read, None when no file is there."""
        file = history.root / path
        try:
            now = file.lstat()
            if not _is_file(file, now, history.root):
                return None
            if self._seen.get(path) == _look_of(now):
                return 0
            # Under the lock no save is half noted.
            with file_lock(file):
                now = file.lstat()
                if not _is_file(file, now, history.root):
                    return None
                content = file.read_bytes()
                history.record(change, [(path, content)])
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError as exc:
            logger.warning("the history could not read %s: %s", file, exc)
            return 0
        age = time.time_ns() - max(now.st_mtime_ns, now.st_ctime_ns)
        if age > _SETTLED_NANOSECONDS:
            self._seen[path] = _look_of(now)
        return len(content)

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
        self.next_scan = self.next_tidy = self.next_forget = self.paused = 0.0

    def is_due(self, now: float, history: VaultHistory) -> bool:
        if history is not self.history:
            self._start_over(history)
        return now >= self.paused and (
            history.has_work
            or now >= min(self.next_scan, self.next_tidy, self.next_forget)
        )

    def run(self, now: float, history: VaultHistory) -> None:
        settings = get_settings()
        try:
            history.commit()
            if now >= self.next_scan and history.root.is_dir():
                self.next_scan = now + settings.watcher_backstop_interval_seconds
                self.scan.run(history)
                history.commit()
            if now >= self.next_tidy:
                self.next_tidy = now + TIDY_INTERVAL_SECONDS
                history.tidy()
            if now >= self.next_forget:
                days = settings.cerebrum_history_retention_days
                if days and history.forget_before(int(time.time()) - days * 86_400):
                    logger.info("dropped versions older than %d days", days)
                    history.commit()
                self.next_forget = now + FORGET_INTERVAL_SECONDS
        except Exception as exc:  # noqa: BLE001 -- the other vaults still have theirs
            self.paused = now + RETRY_SECONDS
            logger.warning("history of %s: %s; trying again", history.root, exc)


async def run_history(app: FastAPI) -> None:
    """Until cancelled. What is waiting then is committed at the next start."""
    rounds: dict[str, Rounds] = {}
    while True:
        await asyncio.sleep(COMMIT_INTERVAL_SECONDS)
        for name, runtime in list(app.state.vaults.items()):
            if runtime.removed or not runtime.available:
                continue
            history = recorder.history_of(runtime.config.root)
            if history is None:
                # Its folder may have been missing until now.
                start_history(runtime.config)
                continue
            mine = rounds.setdefault(name, Rounds())
            now = time.monotonic()
            if mine.is_due(now, history):
                await run_to_end(mine.run, now, history)


def stop_history(app: FastAPI) -> None:
    for runtime in app.state.vaults.values():
        recorder.detach(runtime.config.root)
