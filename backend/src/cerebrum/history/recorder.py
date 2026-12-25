"""Notes every change to a note file in its vault's journal, called by the
code that writes the file, under that file's lock (`notes/file_lock.py`). That
keeps the order and the authors right when two callers save one note at the
same moment."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from cerebrum.history.journal import Change, Entry, Journal
from cerebrum.history.repository import (
    Commit,
    HistoryError,
    Repository,
    blob_id,
)
from cerebrum.history.versions import (
    BEGINNING,
    DamagedError,
    Deleted,
    Version,
    Versions,
)
from cerebrum.notes.wikilinks import is_hidden_path

logger = logging.getLogger(__name__)

# One round of commits holds about this much, and the scan of a vault stops
# this often to let them be made.
BATCH_BYTES = 32_000_000
# With this much waiting, git has been failing for long: no more is kept.
MOST_PENDING_BYTES = 500_000_000
# How long a reader waits for the last saves to be committed.
CATCH_UP_SECONDS = 2.0

_current: ContextVar[Change | None] = ContextVar("history_change", default=None)


class VaultHistory:  # pylint: disable=too-many-instance-attributes
    """The history of one vault, used from any thread."""

    def __init__(self, root: Path, folder: Path) -> None:
        self.root = root.resolve()
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.repository = Repository(folder / "notes.git")
        self._lock = threading.Lock()
        # Held while the repository changes, never by a save.
        self._writing = threading.Lock()
        # Whether `_versions` may lack something the repository has.
        self._is_behind = True
        self._journal = Journal(folder / "journal.sqlite3")
        # The first entry of each change that may still get more.
        self._open: dict[str, int | None] = {}
        self._closed = False
        self._full = False
        # What the newest commit holds, and that with the journal on top.
        self._committed: dict[str, str] = {}
        self._known: dict[str, str] = {}
        self._waiting = 0
        # The last moves that are in a commit.
        self._moves: deque[str] = deque(maxlen=100)
        try:
            self._load()
            self._versions = Versions(folder / "versions.sqlite3")
        except BaseException:
            self._journal.close()
            raise

    def _load(self) -> None:
        self._committed = self.repository.notes()
        last = self.repository.last_entry(self._journal.id)
        with self._lock:
            # In a commit already: the server stopped before dropping them.
            self._journal.drop_through(last)
            known = dict(self._committed)
            for entry in self._journal.each():
                _apply(known, entry.path, entry.content)
            self._known = known
            self._waiting = self._journal.size()

    @contextmanager
    def keep_open(self, change: Change) -> Iterator[None]:
        """Commit `change` only once this ends, so it is one commit."""
        with self._lock:
            self._open[change.id] = None
        try:
            yield
        finally:
            with self._lock:
                del self._open[change.id]

    def _is_closed(self) -> bool:
        return self._closed

    def paths(self) -> list[str]:
        with self._lock:
            return list(self._known)

    @property
    def has_work(self) -> bool:
        with self._lock:
            return self._waiting > 0 and not self._closed

    def record(
        self,
        change: Change,
        notes: Sequence[tuple[str, bytes | None]],
        before: Sequence[tuple[str, bytes | None]] = (),
    ) -> None:
        """`change` left `notes` like this. `before` is how they were just
        before it: a version nobody has seen yet was written by another
        program, and is kept too."""
        with self._lock:
            if self._closed:
                return
            unseen = self._news(before)
            if unseen:
                self._add(outside("edit"), unseen)
            news = self._news(notes)
            if news:
                self._add(change, news)

    def _news(
        self, notes: Sequence[tuple[str, bytes | None]]
    ) -> list[tuple[str, bytes | None]]:
        return [
            (path, content)
            for path, content in notes
            if self._known.get(path) != (None if content is None else blob_id(content))
        ]

    def _add(self, change: Change, notes: Sequence[tuple[str, bytes | None]]) -> None:
        # As `Journal.size` counts.
        size = sum(1 + len(content or b"") for _, content in notes)
        if self._waiting + size > MOST_PENDING_BYTES:
            if not self._full:
                logger.error(
                    "the history of %s keeps no more saves until git works again",
                    self.root,
                )
            self._full = True
            return
        self._full = False
        ids = self._journal.add(change, int(time.time()), notes)
        if change.id in self._open and self._open[change.id] is None:
            self._open[change.id] = ids[0]
        self._waiting += size
        for path, content in notes:
            _apply(self._known, path, content)

    def commit(self) -> int:
        """Turn what is waiting into commits, and return how many."""
        with self._writing:
            return self._commit_all()

    def _commit_all(self) -> int:
        made = self._commit()
        if self._is_behind and not self._is_closed():
            try:
                self._versions.follow(self.repository)
            except HistoryError:
                if self._is_closed():
                    return made
                raise
            self._is_behind = False
        return made

    def _commit(self) -> int:
        made = 0
        while True:
            with self._lock:
                if self._closed:
                    return made
                first_open = min(
                    (first for first in self._open.values() if first is not None),
                    default=None,
                )
                entries = self._journal.entries(first_open, BATCH_BYTES)
                if not entries:
                    if first_open is None:
                        self._waiting = 0
                    return made
            commits = self._commits(entries)
            last = entries[-1].id
            try:
                if commits:
                    self._is_behind = True
                    self.repository.add(commits, (self._journal.id, last))
                with self._lock:
                    if self._is_closed():
                        return made
                    self._journal.drop_through(last)
                    for entry in entries:
                        _apply(self._committed, entry.path, entry.content)
                    size = sum(1 + len(entry.content or b"") for entry in entries)
                    self._waiting = max(1, self._waiting - size)
            except BaseException:
                # Whatever was done or not, start from what is there.
                if not self._is_closed():
                    self._load()
                raise
            made += len(commits)

    def _commits(self, entries: Sequence[Entry]) -> list[Commit]:
        """One commit per change, leaving out what changes nothing."""
        commits = []
        notes_now = dict(self._committed)
        for change, at, notes in _grouped(entries):
            news = {
                path: content
                for path, content in notes.items()
                if notes_now.get(path)
                != (None if content is None else blob_id(content))
            }
            if not news:
                continue
            action = change.action
            if action == "edit" and not any(path in notes_now for path in news):
                action = "create"
            elif action == "edit" and all(c is None for c in news.values()):
                action = "delete"
            elif action == "move" and None in news.values():
                self._moves.append(change.id)
            elif action == "move" and change.id in self._moves:
                # What `_grouped` or a full batch split off.
                action = "relink"
            for path, content in news.items():
                _apply(notes_now, path, content)
            # A move names the note's new place.
            main = next((p for p, c in news.items() if c is not None), next(iter(news)))
            others = len(news) - 1
            subject = f"{action} {main}" + (f" and {others} more" if others else "")
            commits.append(
                Commit(subject, change.account, change.channel, action, at, news)
            )
        return commits

    def tidy(self) -> None:
        with self._lock:
            if not self._closed:
                self._journal.tidy()
        with self._writing:
            self.repository.tidy()

    def forget_before(self, moment: int) -> bool:
        with self._writing:
            self._is_behind = True
            return self.repository.forget_before(moment)

    def versions(self, path: str, before: int | None, limit: int) -> list[Version]:
        """The versions of a note, as `Versions.of_note` gives them, with the
        saves of a moment ago."""
        return self._read(lambda: self._versions.of_note(path, before, limit))

    def now(self) -> str:
        """As `Versions.now`, with the saves of a moment ago."""
        cursor = self._read(self._versions.now)
        if cursor == BEGINNING:
            self._refuse_while_behind()
        return cursor

    def after(self, cursor: str, limit: int) -> tuple[list[Version], str, bool] | None:
        """As `Versions.after`, with the saves of a moment ago."""
        found = self._read(lambda: self._versions.after(cursor, limit))
        if found is None:
            self._refuse_while_behind()
        return found

    def _refuse_while_behind(self) -> None:
        """An index that is still being made knows no cursor yet: a caller sent
        back to the start for it would have to read every note again."""
        if self._is_behind:
            raise HistoryError("the index is not ready")

    def deleted(self) -> list[Deleted]:
        """The notes that are gone, the last deleted first."""
        return self._read(self._versions.deleted)

    def _read[Found](self, read: Callable[[], Found]) -> Found:
        self._catch_up()
        try:
            return read()
        except DamagedError:
            self._is_behind = True
            self._catch_up()
            return read()

    def text(self, version: str, path: str) -> bytes | None:
        """The note at `path` as the commit `version` left it, None when there
        is none, or not any more."""
        return self.repository.read(version, path)

    def _catch_up(self) -> None:
        """Don't make a reader wait for the next round of the background task,
        nor for a long one that is running."""
        with self._lock:
            is_much = self._waiting > BATCH_BYTES
        if is_much or not (self.has_work or self._is_behind):
            return
        # pylint: disable-next=consider-using-with
        if not self._writing.acquire(timeout=CATCH_UP_SECONDS):
            return
        try:
            self._commit_all()
        except HistoryError as exc:
            logger.warning("history of %s: %s; showing what there is", self.root, exc)
        finally:
            self._writing.release()

    def close(self) -> None:
        """What is waiting is committed at the next start."""
        with self._lock:
            if not self._closed:
                self._closed = True
                self._journal.close()
                self._versions.close()


def _apply(notes: dict[str, str], path: str, content: bytes | None) -> None:
    if content is None:
        notes.pop(path, None)
    else:
        notes[path] = blob_id(content)


def _grouped(
    entries: Sequence[Entry],
) -> list[tuple[Change, int, dict[str, bytes | None]]]:
    """The entries of each change together, in the order the changes began.
    An entry stays behind only where a change that began later touched the same
    note, or that note's versions would swap places."""
    groups: list[tuple[Change, int, dict[str, bytes | None]]] = []
    latest: dict[str, int] = {}
    touched: dict[str, int] = {}
    for entry in entries:
        index = latest.get(entry.change.id)
        if index is None or touched.get(entry.path, -1) > index:
            index = len(groups)
            groups.append((entry.change, entry.at, {}))
            latest[entry.change.id] = index
        groups[index][2][entry.path] = entry.content
        touched[entry.path] = index
    return groups


# The vaults that have a history, by resolved folder. Replaced, never changed.
_histories: dict[Path, VaultHistory] = {}
# Those that could not get one, which a restart tries again.
_failed: set[Path] = set()
_registry_lock = threading.Lock()


def history_of(root: Path) -> VaultHistory | None:
    return _histories.get(root.resolve()) if _histories else None


def has_failed(root: Path) -> bool:
    """Whether the vault at `root` should have a history and could not get one."""
    return root.resolve() in _failed


def attach(root: Path, folder: Path) -> None:
    """Record the changes to the vault at `root` from now on. Never raises:
    without git, or with a damaged repository, the vault is served without a
    history."""
    global _histories  # pylint: disable=global-statement
    with _registry_lock:
        if root.resolve() in _histories or root.resolve() in _failed:
            return
        try:
            history = VaultHistory(root, folder)
        except Exception as exc:  # noqa: BLE001 -- the notes matter more
            _failed.add(root.resolve())
            logger.error("no history is kept for the vault at %s: %s", root, exc)
            return
        _histories = {**_histories, history.root: history}


def detach(root: Path) -> None:
    global _histories  # pylint: disable=global-statement
    with _registry_lock:
        _failed.discard(root.resolve())
        history = _histories.get(root.resolve())
        if history is None:
            return
        _histories = {r: h for r, h in _histories.items() if h is not history}
    history.close()


def outside(action: str) -> Change:
    """A change that did not come through Cerebrum."""
    return Change(uuid.uuid4().hex, action, "outside")


@contextmanager
def change(
    root: Path, action: str, account: str | None, channel: str
) -> Iterator[None]:
    """Every note written in this block, in this thread, was changed by
    `account`, as one change. None for a change from outside Cerebrum."""
    history = history_of(root)
    if history is None:
        yield
        return
    this = Change(uuid.uuid4().hex, action, channel, account)
    token = _current.set(this)
    try:
        with history.keep_open(this):
            yield
    finally:
        _current.reset(token)


def _record(
    file: Path,
    notes: Callable[[], Sequence[tuple[Path, bytes | None]]],
    before: Callable[[], Sequence[tuple[Path, bytes | None]]],
    action: str,
) -> None:
    if not _histories:
        return
    file = file.resolve()
    history = next(
        (h for h in _histories.values() if file.is_relative_to(h.root)), None
    )
    if history is None:
        return

    def named(
        files: Sequence[tuple[Path, bytes | None]],
    ) -> list[tuple[str, bytes | None]]:
        paths = [
            (f.resolve().relative_to(history.root).as_posix(), c) for f, c in files
        ]
        return [(path, c) for path, c in paths if not is_hidden_path(path)]

    try:
        history.record(
            _current.get() or outside(action), named(notes()), named(before())
        )
    except Exception:  # noqa: BLE001 -- the note is saved; the next scan finds it
        logger.warning("could not add %s to the history", file, exc_info=True)


def saved(file: Path, content: bytes, before: bytes | None) -> None:
    """`file` was written. `before` is what it held, None when it
    is new. The caller holds its lock."""
    _record(file, lambda: [(file, content)], lambda: [(file, before)], "edit")


def removed(file: Path, before: bytes | None) -> None:
    """`file` was deleted, or put in the trash."""
    _record(file, lambda: [(file, None)], lambda: [(file, before)], "delete")


def moved(old: Path, new: Path) -> None:
    """The note at `old` is at `new` now, with the same bytes. A place in the
    trash is no place in the history."""

    def notes() -> list[tuple[Path, bytes | None]]:
        return [(old, None), (new, new.read_bytes())]

    _record(new, notes, lambda: [(old, notes()[1][1])], "move")
