"""The embedding worker: vectors follow the notes without slowing a save
(KTD4, R5).

One thread serves every vault of the process. A save writes the note's rows
at once, so keyword search finds it, and leaves its vector stale; the index
write signals the worker (a hook in `index/db.py`), which then
embeds the notes whose stored vector is missing, made from other text, or
made by another model. The endpoint is called with no lock held; only the
short write of the finished vectors is a `writing` block of the index, and it
drops a result whose note changed meanwhile (the next pass embeds the new
text).

Off means off: with no embeddings endpoint configured no worker is made, so
there is no thread, no request and no log line (`start_embedding_worker`).

When the endpoint cannot answer (unreachable, slow, an error status other
than a plain refusal of the text) nothing is recorded about any note and the
worker backs off, doubling its wait up to five minutes. A text the endpoint
refuses (`EmbeddingsRejectedError`) is recorded with a NULL vector under the
note's current hash, so it is not asked again until the note or the model
changes. When every note of a batch is refused, though, it is the endpoint
refusing the request, so it counts as an outage and nothing is recorded.
An HTTP 500 on a batch is asked again one note at a time, the same way: a
note the endpoint fails on while it answers for the others is recorded
like a refused one, so it cannot hold back the rest of the queue.
Neither ever fails a save: the note stays keyword-searchable.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cerebrum.index.db import (
    add_note_written_hook,
    remove_note_written_hook,
)
from cerebrum.index.index_file import IndexFile
from cerebrum.search import embeddings, vectors
from cerebrum.search.embeddings import (
    EmbeddingsRejectedError,
    EmbeddingsServerError,
    EmbeddingsUnavailableError,
    Vector,
)
from cerebrum.settings import get_settings

if TYPE_CHECKING:
    from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

THREAD_NAME = "cerebrum-embedding-worker"
# The wait after the first failure of an outage, doubled after each further
# one up to `MAX_BACKOFF_SECONDS`; any answer ends the outage.
FIRST_BACKOFF_SECONDS = 5.0
MAX_BACKOFF_SECONDS = 300.0

# The notes that need a vector, newest first so a note just saved is not
# queued behind a backlog. The body is read from the search table (what the
# index was built from), cut to what the model reads: a note's hash, text
# and vector are then consistent by construction, with no file read.
#
# A note needs one when it has no row, its row was made from other text, or
# the model differs. The model id gains the vector width after the first
# answer of a process (`embeddings.model_id`); until then a stored
# `name/width` counts as current, so a restart does not embed every note
# again. A failure marker may hold the bare name, which also counts.
#
# The query is driven from `notes`, walking `idx_notes_mtime` newest first,
# and the search table is joined last (CROSS JOIN fixes the order): left to
# itself the planner scans the whole search table, bodies included, and sorts.
_PENDING = """
    SELECT n.path, n.title, n.description, n.content_hash,
           substr(f.body, 1, :chars) AS body
    FROM notes n
    LEFT JOIN note_vectors v ON v.path = n.path
    CROSS JOIN notes_fts f
    WHERE f.rowid = n.id
      AND (v.path IS NULL
           OR v.content_hash != n.content_hash
           OR (v.model != :current AND v.model != :name
               AND NOT (:width_unknown
                        AND substr(v.model, 1, length(:name) + 1) = :name || '/')))
    ORDER BY n.mtime DESC, n.path
    LIMIT :limit
"""

_STORE = """
    INSERT INTO note_vectors (path, content_hash, model, vector)
    VALUES (?, ?, ?, ?)
    ON CONFLICT(path) DO UPDATE SET
        content_hash = excluded.content_hash,
        model = excluded.model,
        vector = excluded.vector
"""


@dataclass(frozen=True)
class _Pending:
    path: str
    title: str
    description: str | None
    content_hash: str
    body: str

    @property
    def passage(self) -> tuple[str, str | None, str]:
        return (self.title, self.description, self.body)


class EmbeddingWorker:  # pylint: disable=too-many-instance-attributes
    """Embeds the notes of every registered vault, on one thread."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        batch_size: int = embeddings.BATCH_SIZE,
    ) -> None:
        self._clock = clock
        self._batch_size = batch_size
        # Guards the fields below; never held while waiting on anything but
        # itself, and never while entering a `writing` block (an index
        # write enters one and then takes this, through `signal`).
        self._cond = threading.Condition()
        self._vaults: dict[str, VaultRuntime] = {}
        self._dirty = False
        self._working = False
        self._stopping = False
        self._thread: threading.Thread | None = None
        # The outage state: how long the next wait is, and until when.
        self._backoff = 0.0
        self._retry_at = 0.0

    # Lifecycle.

    def start(self) -> None:
        """Start the thread, and listen for index writes."""
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._dirty = True
            self._thread = threading.Thread(
                target=self._loop, name=THREAD_NAME, daemon=True
            )
            thread = self._thread
        add_note_written_hook(self.signal)
        embeddings.on_outage(self.signal)
        thread.start()

    def stop(self) -> None:
        """Wait for the batch in flight (at most one request, which the
        client timeout bounds), then end the thread. Safe to call again, or
        without `start`."""
        with self._cond:
            thread = self._thread
            if thread is None:
                return
            self._stopping = True
            self._cond.notify_all()
        remove_note_written_hook(self.signal)
        embeddings.on_outage(None)
        patience = 4 * get_settings().cerebrum_embeddings_timeout_seconds + 5
        thread.join(patience)
        if thread.is_alive():
            logger.warning(
                "the embedding worker did not stop within %.0f s; leaving it", patience
            )
        else:
            with self._cond:
                self._thread = None

    @property
    def is_running(self) -> bool:
        with self._cond:
            return self._thread is not None and self._thread.is_alive()

    # Vaults.

    def register(self, runtime: VaultRuntime) -> None:
        """Serve `runtime`'s vault from now on: called when its scan ends."""
        with self._cond:
            self._vaults[runtime.config.name] = runtime
            self._dirty = True
            self._cond.notify_all()

    def unregister(self, runtime: VaultRuntime) -> None:
        """Stop serving `runtime`'s vault. A batch of it in flight is
        dropped, not written."""
        with self._cond:
            if self._vaults.get(runtime.config.name) is runtime:
                del self._vaults[runtime.config.name]

    def vault_names(self) -> list[str]:
        with self._cond:
            return list(self._vaults)

    def _serving(self, runtime: VaultRuntime) -> bool:
        with self._cond:
            return self._vaults.get(runtime.config.name) is runtime

    # Waking and waiting.

    def signal(self) -> None:
        """Something was written to an index: look for notes to embed.
        Only sets a flag, so it is safe inside a save."""
        with self._cond:
            self._dirty = True
            self._cond.notify_all()

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until nothing is pending: no pass is running or wanted.
        True when that happened, False after `timeout` seconds. A worker
        waiting out a backoff counts as idle."""
        with self._cond:
            return self._cond.wait_for(
                lambda: not self._dirty and not self._working, timeout
            )

    @property
    def backoff_seconds(self) -> float:
        """The wait imposed by the current outage; 0 when the endpoint is
        answering."""
        with self._cond:
            return self._backoff

    def _loop(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda: self._dirty or self._stopping, self._wait_timeout()
                )
                if self._stopping:
                    return
                self._dirty = False
                self._working = True
            more = False
            try:
                more = self.run_once()
            except Exception:  # noqa: BLE001 -- the thread must outlive a bad pass
                logger.exception("the embedding worker's pass failed")
            finally:
                with self._cond:
                    self._working = False
                    self._dirty = self._dirty or more
                    self._cond.notify_all()

    def _wait_timeout(self) -> float | None:
        """How long to sleep with nothing signalled: forever, except while
        backing off, when the retry is due."""
        with self._cond:
            if self._backoff == 0:
                return None
            return max(self._retry_at - self._clock(), 0.0)

    # One pass.

    def run_once(self) -> bool:
        """Embed one batch of each registered vault. Returns whether more
        work is waiting (another batch, or a result dropped because its note
        changed), which the thread answers with another pass at once. An
        outage ends the pass and returns False: the retry is the backoff's."""
        with self._cond:
            vaults = list(self._vaults.values())
            if self._clock() < self._retry_at:
                return False
        more = False
        for runtime in vaults:
            with self._cond:
                if self._stopping:
                    break
            try:
                more = self._serve(runtime) or more
            except EmbeddingsUnavailableError:
                self._begin_or_extend_backoff()
                return False
            except Exception:  # noqa: BLE001 -- one vault must not stop the rest
                logger.warning(
                    "vault %r: could not embed its notes",
                    runtime.config.name,
                    exc_info=True,
                )
        if embeddings.is_down():
            # Nobody else asks when no note waits: a search failed, or one note
            # did and the next pass has nothing to send.
            try:
                embeddings.check()
            except EmbeddingsUnavailableError:
                self._begin_or_extend_backoff()
                return False
        # A pass due for its retry that met no outage ends the backoff, even
        # when it had nothing to send (the note deleted, the vault removed
        # meanwhile): a backoff left standing past its retry would have the
        # thread wake at once, again and again, with nothing to do.
        self._answered()
        return more

    def _begin_or_extend_backoff(self) -> None:
        with self._cond:
            self._backoff = (
                FIRST_BACKOFF_SECONDS
                if self._backoff == 0
                else min(self._backoff * 2, MAX_BACKOFF_SECONDS)
            )
            self._retry_at = self._clock() + self._backoff

    def _answered(self) -> None:
        """The endpoint gave an answer: the outage, if any, is over."""
        with self._cond:
            self._backoff = 0.0
            self._retry_at = 0.0

    def _serve(self, runtime: VaultRuntime) -> bool:
        """One batch of `runtime`'s vault; whether more is waiting."""
        if runtime.is_over or not runtime.available:
            return False
        index = runtime.index
        batch = self._pending(index)
        if not batch:
            return False
        dropped = self._embed_and_store(runtime, index, batch)
        return dropped or len(batch) >= self._batch_size

    def _pending(self, index: IndexFile) -> list[_Pending]:
        name = get_settings().cerebrum_embeddings_model
        current = embeddings.model_id()
        with index.reading() as conn:
            rows = conn.execute(
                _PENDING,
                {
                    "chars": embeddings.MAX_PASSAGE_CHARS,
                    "current": current,
                    "name": name,
                    "width_unknown": int(current == name),
                    "limit": self._batch_size,
                },
            ).fetchall()
        return [
            _Pending(
                path=row["path"],
                title=row["title"],
                description=row["description"],
                content_hash=row["content_hash"],
                body=row["body"],
            )
            for row in rows
        ]

    def _embed_and_store(
        self, runtime: VaultRuntime, index: IndexFile, batch: list[_Pending]
    ) -> bool:
        """Embed `batch` with no lock held and store the results. Returns
        whether a result was dropped because its note changed meanwhile."""
        try:
            made = embeddings.embed_passages([note.passage for note in batch])
        except EmbeddingsRejectedError:
            # One bad text fails its whole request: find it by asking again
            # one at a time (a single note's refusal is its own).
            if len(batch) == 1:
                self._answered()
                return self._store(runtime, index, [(batch[0], None)], refused=batch)
            return self._embed_taking_turns(runtime, index, batch)
        except EmbeddingsServerError:
            # The service failing, or failing on one text: one at a time
            # tells which, or the same batch would fail on every retry and
            # hold back every older note.
            if len(batch) == 1:
                raise
            return self._embed_taking_turns(runtime, index, batch)
        self._answered()
        return self._store(runtime, index, list(zip(batch, made, strict=True)))

    def _embed_taking_turns(
        self, runtime: VaultRuntime, index: IndexFile, batch: list[_Pending]
    ) -> bool:
        results: list[tuple[_Pending, Vector | None]] = []
        refused: list[_Pending] = []
        refused_all = False
        dropped = False
        try:
            for note in batch:
                with self._cond:
                    if self._stopping:
                        break
                try:
                    vector = embeddings.embed_passages([note.passage])[0]
                except (EmbeddingsRejectedError, EmbeddingsServerError):
                    results.append((note, None))
                    refused.append(note)
                else:
                    results.append((note, vector))
                    self._answered()
            # Every note of the batch refused, one by one, is the endpoint
            # refusing the request (a proxy, a setting), not the texts:
            # marking them would leave the vault keyword-only until each
            # note is edited. Back off as for an outage instead.
            refused_all = len(refused) == len(batch)
        finally:
            # What was learned before an outage or a stop is kept.
            if not refused_all:
                dropped = self._store(runtime, index, results, refused=refused)
        if refused_all:
            logger.warning(
                "vault %r: the embeddings endpoint refused every note of a "
                "batch of %d; check its settings. Trying again later",
                runtime.config.name,
                len(batch),
            )
            raise EmbeddingsUnavailableError("every note of a batch was refused")
        return dropped

    def _store(
        self,
        runtime: VaultRuntime,
        index: IndexFile,
        results: list[tuple[_Pending, Vector | None]],
        *,
        refused: list[_Pending] | None = None,
    ) -> bool:
        """Write the finished vectors (a refused note's as NULL), each only
        if its note still has the hash it was embedded from. Returns whether
        any was dropped. Nothing is written for a vault that was removed."""
        if not results:
            return False
        model = embeddings.model_id()
        dropped = False
        with index.writing() as conn:
            if not self._serving(runtime) or runtime.is_over:
                return False
            for note, vector in results:
                current = conn.execute(
                    "SELECT 1 FROM notes WHERE path = ? AND content_hash = ?",
                    (note.path, note.content_hash),
                ).fetchone()
                if current is None:
                    dropped = True
                    continue
                blob = None if vector is None else vectors.to_blob(vector)
                conn.execute(_STORE, (note.path, note.content_hash, model, blob))
        for note in refused or []:
            logger.warning(
                "vault %r: the embeddings endpoint refused or failed on %s; "
                "it stays keyword-only until the note or the model changes",
                runtime.config.name,
                note.path,
            )
        return dropped


def start_embedding_worker() -> EmbeddingWorker | None:
    """The process's worker, started, or None when no embeddings endpoint is
    configured: then nothing runs and nothing is logged (R3)."""
    if not embeddings.configured():
        return None
    worker = EmbeddingWorker()
    worker.start()
    return worker
