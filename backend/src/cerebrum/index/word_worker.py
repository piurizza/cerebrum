"""Keeps the word indexes up to date (`word_index.py`), on one thread for all vaults.

A search reads the notes that changed since itself, so nobody waits for this."""

from __future__ import annotations

import logging
import threading

from cerebrum.index.db import add_note_written_hook, remove_note_written_hook
from cerebrum.index.index_file import IndexFile

logger = logging.getLogger(__name__)

THREAD_NAME = "cerebrum-words"

# Saves that come close together are taken over in one go.
_GATHER_SECONDS = 0.2
# Another process may be at it, or have stopped halfway.
_LOOK_AGAIN_SECONDS = 30.0


class WordWorker:
    def __init__(self) -> None:
        # Guards the two below. Never held while an index is in use.
        self._lock = threading.Lock()
        self._indexes: list[IndexFile] = []
        # Held for a batch, and to look at whether an index is still served.
        self._at_work = threading.Lock()
        self._thread: threading.Thread | None = None
        self._changed = threading.Event()
        self._stopping = threading.Event()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._loop, name=THREAD_NAME, daemon=True
            )
        add_note_written_hook(self.signal)
        self._thread.start()

    def stop(self) -> None:
        """Waits for the batch in flight."""
        remove_note_written_hook(self.signal)
        self._stopping.set()
        self._changed.set()
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join()

    def add(self, index: IndexFile) -> None:
        """Serves `index` from now on: called when its scan has ended, so that the
        scan and this don't take turns."""
        with self._lock:
            if index not in self._indexes:
                self._indexes.append(index)
        self._changed.set()

    def remove(self, index: IndexFile) -> None:
        """Waits for a batch of `index` in flight, then leaves it alone."""
        with self._at_work, self._lock:
            if index in self._indexes:
                self._indexes.remove(index)

    def signal(self) -> None:
        """A note was written. Only sets a flag."""
        self._changed.set()

    def _loop(self) -> None:
        while not self._stopping.is_set():
            self._changed.wait(_LOOK_AGAIN_SECONDS)
            self._stopping.wait(_GATHER_SECONDS)
            self._changed.clear()
            with self._lock:
                indexes = list(self._indexes)
            for index in indexes:
                self._bring_up_to_date(index)

    def _bring_up_to_date(self, index: IndexFile) -> None:
        """One batch, so that one large vault doesn't keep the others waiting."""
        with self._at_work:
            with self._lock:
                served = index in self._indexes
            if self._stopping.is_set() or not served or index.words is None:
                return
            try:
                if index.words.update(index):
                    self._changed.set()
            except Exception:  # noqa: BLE001 -- the thread must outlive a bad pass
                logger.warning("could not update %s", index.words.folder, exc_info=True)
