"""A second index of the words of a large vault, for ranking a search fast.

SQLite scores every note that has any word of the query: with 100,000 notes that
is a tenth of a second for a sentence. Tantivy skips the notes that can't reach
the first places. It only proposes them here: each is scored again with SQLite's
formula, from the word counts kept with it, so the answer is the one SQLite gives.

- It lives in the folder `<index file>-words/<id>/` and is derived from the index as
  that is from the notes. The table `word_index` says which folder is in use.
- A trigger notes each changed note in `word_changes`, in the transaction of the
  change. `update` brings the folder up to date, in one process at a time. Until then
  a search reads those notes from SQLite, so it always sees what was saved.
- What it can't answer, or any trouble with it, leaves the search to SQLite.
"""

from __future__ import annotations

import functools
import heapq
import json
import logging
import math
import shutil
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import tantivy

from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.index.scope import NoteScope
from cerebrum.index.search_query import QueryTerm
from cerebrum.index.word_counts import (
    K1,
    LEAST_IDF,
    TITLE_WEIGHT,
    Note,
    SplitterError,
    Word,
    damping_of,
    distance,
    splitter,
    stems_of,
    totals,
)

_T = TypeVar("_T")

logger = logging.getLogger(__name__)

# A smaller vault is searched as fast without.
FEWEST_NOTES = 2_000
# Goes up when what is stored for a note changes: every folder is then made again.
_VERSION = 2
# Changed notes a search reads itself. With more it is left to SQLite.
_MOST_CHANGED = 50
# Nor when they are longer than this together: splitting them takes too long.
_MOST_CHANGED_LETTERS = 1_000_000
_BATCH = 500
_WRITER_BYTES = 30_000_000
# Beginnings of a word that are stored. Longer ones are left to SQLite.
_LONGEST_START = 32
# How many proposed notes to go through at most, when a filter drops many.
_MOST_PROPOSED = 5_000
# And how much to spend on scoring them before SQLite is as fast: for each note one for
# each word of the query, and four to read it. SQLite scores every note that has a word,
# at about half of one for each: a search that ends up there costs it half more at most.
_LEAST_SPENT = 8_000
_SPENT_A_NOTE = 0.25
# The part of it for notes with a phrase: all of those are scored, also the long ones.
_FOR_PHRASES = 0.25
# Of the first of them, as many more than asked for.
_SPARE = 25
_MOST_WANTED = 200
# How many notes may have a phrase or an id, for the rest to be ranked here.
_MOST_WITH_PHRASE = 300
# Words spelled nearly like another. For more, SQLite's own list is as fast.
_MOST_NEAR = 3_000
# Longer ones are not kept to be found by a word spelled wrong.
_LONGEST_KEPT = 64
# After an error.
_REST_SECONDS = 60

_REPLACED = (
    "EXISTS (SELECT 1 FROM properties"
    " WHERE source_path = path AND key = 'superseded_by')"
)

# Once no proposed note can still come before those found, a search has ended. So
# Tantivy's score of a note times `_Search._highest` must never be under the real one:
# - It keeps the length of a note rounded down, which only makes scores higher.
# - A note must not count as longer than it is, as one of long words would, with more
#   beginnings. So each gets this many entries for each of its words. Few have more:
#   a short one with a long title. With a score that can be too low by more than
#   `_FIRM`, it gets the entry `_LOOSE` and is searched for on its own, so that it
#   doesn't slow down every search. `slack` in `word_index` is that of the worst.
# - Its average length counts replaced and deleted notes until it drops them, so the
#   average it has is read from it (`_average_in`).
_ENTRIES_A_WORD = 16
_LOOSE = "!"
_FIRM = 1.05
# It has only 7 digits.
_ROUNDING = 1.001
# Its average length may be this much too short before the folder is made again.
_MOST_BEHIND = 1.3


@dataclass(frozen=True)
class _Phrase:
    """Words that stand together: what SQLite gives each note for them."""

    scores: Mapping[int, float]


@dataclass(frozen=True)
class _Opened:
    name: str
    generation: int
    searcher: tantivy.Searcher
    # Of the folder's list of words.
    known: tantivy.Searcher
    # How many notes have an entry, once asked for.
    having: dict[str, int] = field(default_factory=dict)
    # The average length it scores with, in words, once asked for.
    averages: list[float] = field(default_factory=list)


def _schema() -> tantivy.Schema:
    builder = tantivy.SchemaBuilder()
    builder.add_integer_field("id", indexed=True, fast=True)
    builder.add_text_field("words", tokenizer_name="whitespace", index_option="freq")
    # What `Note` holds: the length, then the counts, from the next line on.
    builder.add_bytes_field("note", stored=True, indexed=False)
    return builder.build()


_SCHEMA = _schema()


def _known_schema() -> tantivy.Schema:
    builder = tantivy.SchemaBuilder()
    builder.add_text_field(
        "word", tokenizer_name="raw", index_option="basic", stored=True
    )
    return builder.build()


# Each word that a note has, or had, once: Tantivy finds those near to another, but
# doesn't say which they are when it is asked for notes. In a folder of its own.
_KNOWN_SCHEMA = _known_schema()
_KNOWN = "known"


def _entries(note: Note) -> list[str]:
    """What Tantivy indexes for a note: `=word` for each word, and each beginning."""
    entries: list[str] = []
    for line in note.counts.split("\n")[1:-1]:
        word, _, times = line.rpartition(" ")
        starts = [word[:end] for end in range(1, min(len(word), _LONGEST_START) + 1)]
        entries += [f"={word}", *starts] * int(times)
    entries += ["#"] * (note.length * _ENTRIES_A_WORD - len(entries))
    return entries


def _slack(note: Note, entries: int, average: float) -> float:
    """By how much Tantivy's score of a note can be too low at most: when a word is
    there once. With half the average, as that can go down later: `_lost_slack`."""
    counted = max(entries / _ENTRIES_A_WORD, note.length)
    average /= 2
    return (1 + damping_of(counted, average)) / (1 + damping_of(note.length, average))


def _lost_slack(state: sqlite3.Row, average: float) -> bool:
    """Whether `slack` no longer holds, as notes are now so much shorter."""
    return bool(average < state["average"] / 2)


def _average_in(explanation: Any) -> float | None:
    """The average length in what Tantivy says of a score."""
    if str(explanation.get("description", "")).startswith("avgdl"):
        return float(explanation["value"]) / _ENTRIES_A_WORD
    for part in explanation.get("details", []):
        average = _average_in(part)
        if average is not None:
            return average
    return None


def _words_of(term: QueryTerm) -> list[Word] | None:
    """None for a phrase or a very long word, which only SQLite can look up."""
    stems = stems_of(term.text)
    if len(stems) > 1 or (stems and len(stems[0]) > _LONGEST_START):
        return None
    return [Word(stem, term.starts) for stem in stems]


def _wanted(
    conn: sqlite3.Connection, groups: Sequence[Sequence[QueryTerm]], every: bool
) -> list[list[Word | _Phrase]] | None:
    """None when a group has no word (`_`), or a phrase would be too much work."""
    phrases: dict[QueryTerm, _Phrase | None] = {}
    wanted = []
    for group in groups:
        words: list[Word | _Phrase] = []
        for term in group:
            found = _words_of(term)
            if found is not None:
                words += found
                continue
            if term not in phrases:
                phrases[term] = None if every else _phrase(conn, term)
            phrase = phrases[term]
            if phrase is None:
                return None
            words.append(phrase)
        if not words:
            return None
        wanted.append(words)
    return wanted or None


def _phrase(conn: sqlite3.Connection, term: QueryTerm) -> _Phrase | None:
    """None when many notes have it."""
    rows = read_rows(
        conn,
        # As text: SQLite before 3.46 may round a number in JSON.
        "SELECT rowid AS id, format('%!.17g',"
        f" -bm25(notes_fts, {TITLE_WEIGHT}.0, 1.0)) AS score"
        " FROM notes_fts WHERE notes_fts MATCH ?"
        f" LIMIT {_MOST_WITH_PHRASE + 1}",
        (str(term),),
    )
    if len(rows) > _MOST_WITH_PHRASE:
        return None
    return _Phrase({row["id"]: float(row["score"]) for row in rows})


class WordIndex:
    """The word index of one vault. Safe to use from any thread."""

    def __init__(self, index_path: Path) -> None:
        self.folder = words_folder(index_path)
        self._lock = threading.Lock()
        self._opened: _Opened | None = None
        self._rest_until = 0.0
        # The folder a search failed in, or was slowed down by, to be made again.
        self._damaged: str | None = None
        self._changed: dict[tuple[str, int, int, int], Note] = {}

    # Searching.

    def ranked(  # pylint: disable=too-many-arguments
        self,
        conn: sqlite3.Connection,
        groups: Sequence[Sequence[QueryTerm]],
        limit: int,
        *,
        every: bool,
        scope: NoteScope,
        keeps: Callable[[list[str]], bool] | None,
    ) -> list[dict[str, Any]] | None:
        """The rows `db.search_notes` gets from SQLite for these terms, or None
        when SQLite has to be asked. Only notes in `scope`, whose tags `keeps`
        accepts. `conn` is reading.

        The folder may be newer than what `conn` reads, when an update ends just
        then. That one search can then score a note as it is a moment later."""
        if not 0 < limit <= _MOST_WANTED:
            return None

        def ask(folder: _Folder) -> list[dict[str, Any]] | None:
            words = _wanted(conn, groups, every)
            if words is None:
                return None
            search = _Search(folder, words, every)
            rows = search.rows(limit, scope, keeps)
            if search.is_behind:
                self._damaged = folder.state["name"]
            return rows

        return self._asked(conn, ask)

    def having(
        self, conn: sqlite3.Connection, terms: Sequence[QueryTerm]
    ) -> list[int | None] | None:
        """How many notes have each of `terms`, None for one that SQLite has to be
        asked for. None at all when that is so for each."""

        def ask(folder: _Folder) -> list[int | None]:
            found = [_words_of(term) for term in terms]
            return [
                folder.having(words[0]) if words is not None and words else None
                for words in found
            ]

        return self._asked(conn, ask)

    def near(
        self, conn: sqlite3.Connection, stem: str, most: int
    ) -> list[tuple[str, int]] | None:
        """The words, as the index has them, that are at most `most` letters away
        from `stem`, with how many notes have each. Maybe others too. None when
        SQLite has to be asked."""

        def ask(folder: _Folder) -> list[tuple[str, int]] | None:
            words = folder.near(stem, most)
            if words is None:
                return None
            counted = [(word, folder.having(Word(word, False))) for word in words]
            return [(word, notes) for word, notes in counted if notes]

        return self._asked(conn, ask)

    def _asked(
        self, conn: sqlite3.Connection, ask: Callable[[_Folder], _T | None]
    ) -> _T | None:
        """What `ask` finds in the folder, None when that can't be used now."""
        if time.monotonic() < self._rest_until:
            return None
        state = _usable(conn)
        if state is None:
            return None
        try:
            changed = self._changed_notes(conn, state)
            if changed is None:
                return None
            opened = self._open(state["name"], state["generation"])
            return ask(_Folder(conn, opened, changed, state))
        except SplitterError as exc:
            logger.warning("SQLite answers a search in %s: %s", self.folder, exc)
            return None
        except sqlite3.Error:
            raise
        except BaseException as exc:
            self._rest(exc)
            self._damaged = state["name"]
            return None

    def _changed_notes(
        self, conn: sqlite3.Connection, state: sqlite3.Row
    ) -> dict[int, Note | None] | None:
        """Those the folder doesn't have as they are now, None for a deleted one.
        No answer at all when there are too many."""
        waiting = read_rows(
            conn,
            "SELECT c.note_id, c.number, f.title, f.body FROM"
            f" (SELECT * FROM word_changes LIMIT {_MOST_CHANGED + 1}) c"
            " LEFT JOIN notes_fts f ON f.rowid = c.note_id",
        )
        if len(waiting) > _MOST_CHANGED:
            return None
        known = self._changed
        # The numbers begin again after an update.
        keys = {
            row["note_id"]: (
                state["name"],
                state["generation"],
                row["note_id"],
                row["number"],
            )
            for row in waiting
        }
        new = [
            (row["note_id"], row["title"], row["body"])
            for row in waiting
            if row["title"] is not None and keys[row["note_id"]] not in known
        ]
        if sum(len(body) for _, _, body in new) > _MOST_CHANGED_LETTERS:
            return None
        read = splitter.notes(new) if new else {}
        notes: dict[int, Note | None] = {}
        kept: dict[tuple[str, int, int, int], Note] = {}
        for row in waiting:
            key = keys[row["note_id"]]
            note = None
            if row["title"] is not None:
                note = kept[key] = known.get(key) or read[row["note_id"]]
            notes[row["note_id"]] = note
        # Replaced, never changed: other threads read it.
        self._changed = kept
        return notes

    def _open(self, name: str, generation: int) -> _Opened:
        opened = self._opened
        if opened is None or (opened.name, opened.generation) != (name, generation):
            with self._lock:
                opened = self._opened
                # Never back to an older one, for a read that began earlier.
                if opened is None or (
                    opened.name != name or opened.generation < generation
                ):
                    # Never makes one: it would be empty, and look fine.
                    folder = self.folder / name
                    index = tantivy.Index.open(str(folder))
                    known = tantivy.Index.open(str(folder / _KNOWN))
                    opened = _Opened(
                        name, generation, index.searcher(), known.searcher()
                    )
                    self._opened = opened
        return opened

    def _rest(self, exc: BaseException) -> None:
        # Tantivy's panics are no `Exception`.
        if isinstance(exc, KeyboardInterrupt | SystemExit | GeneratorExit):
            raise exc
        logger.warning(
            "the word index %s failed (%s); searches do without it for now",
            self.folder,
            exc,
        )
        self._rest_until = time.monotonic() + _REST_SECONDS
        self._opened = None

    # Keeping it up to date.

    def update(self, index: IndexFile) -> bool:
        """Takes up to a batch of changed notes over, and makes the folder first
        when the vault has become large. Whether more are waiting."""
        if time.monotonic() < self._rest_until:
            return False
        try:
            return self._update(index)
        except sqlite3.Error:
            raise
        except BaseException as exc:
            self._rest(exc)
            # Made again after the rest: what is there may be damaged.
            with index.writing() as conn:
                conn.execute("DELETE FROM word_index")
            return False

    def _update(self, index: IndexFile) -> bool:
        if not index.is_there():
            # Its vault was removed, maybe by another process: leave no folder.
            return False
        with index.reading() as conn:
            state = _state(conn)
            _, average = totals(conn)
            [notes] = conn.execute("SELECT count(*) FROM notes").fetchone()
            [waits] = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM word_changes)"
            ).fetchone()
        if state is None and notes < FEWEST_NOTES:
            return False
        if not notes:
            with index.writing() as conn:
                conn.execute("DELETE FROM word_index")
            shutil.rmtree(self.folder, ignore_errors=True)
            return False
        if state is None or not self._is_good(state, average):
            self._begin(index)
            return True
        if not waits:
            if not state["ready"]:
                _mark_ready(index, state["name"])
            return False
        return self._take_over(index, state)

    def _is_good(self, state: sqlite3.Row, average: float) -> bool:
        if state["version"] != _VERSION or state["name"] == self._damaged:
            return False
        if _lost_slack(state, average):
            return False
        file = self.folder / state["name"] / "meta.json"
        return bool(state["generation"] == 0) or file.exists()

    def _begin(self, index: IndexFile) -> None:
        name = uuid.uuid4().hex
        with index.writing() as conn:
            conn.execute("DELETE FROM word_index")
            conn.execute(
                "INSERT INTO word_index (name, version, generation, ready, slack,"
                " average) VALUES (?, ?, 0, 0, 1, 0)",
                (name, _VERSION),
            )
            conn.execute("DELETE FROM word_changes")
            conn.execute("INSERT INTO word_changes SELECT id, 1 FROM notes")
        if self.folder.is_dir():
            for other in self.folder.iterdir():
                if other.name != name:
                    shutil.rmtree(other, ignore_errors=True)

    def _writer(self, state: sqlite3.Row) -> tantivy.IndexWriter | None:
        """None while another process has it."""
        folder = self.folder / state["name"]
        if state["generation"] == 0:
            folder.mkdir(parents=True, exist_ok=True)
            words = tantivy.Index(_SCHEMA, path=str(folder))
        else:
            words = tantivy.Index.open(str(folder))
        try:
            return words.writer(_WRITER_BYTES, 1)
        except ValueError as exc:
            if "LockBusy" in str(exc):
                return None
            raise

    def _take_over(self, index: IndexFile, state: sqlite3.Row) -> bool:
        writer = self._writer(state)
        if writer is None:
            # Look again later.
            return True
        # Read only now, as another process may have just ended.
        with index.reading() as conn:
            rows = read_rows(
                conn,
                "SELECT c.note_id, c.number, f.title, f.body FROM"
                f" (SELECT * FROM word_changes LIMIT {_BATCH}) c"
                " LEFT JOIN notes_fts f ON f.rowid = c.note_id",
            )
            _, average = totals(conn)
        texts = [
            (row["note_id"], row["title"], row["body"])
            for row in rows
            if row["title"] is not None
        ]
        for row in rows:
            writer.delete_documents_by_term("id", row["note_id"])
        notes = splitter.notes(texts)
        # Before the notes: a word too many does no harm.
        self._add_known(state, {word for note in notes.values() for word in note.words})
        slack = 1.0
        for number, note in notes.items():
            entries = _entries(note)
            own = _slack(note, len(entries) + 1, average)
            slack = max(slack, own)
            if own > _FIRM:
                entries.append(_LOOSE)
            writer.add_document(
                tantivy.Document(
                    id=number,
                    words=" ".join(entries),
                    note=f"{note.length}{note.counts}".encode(),
                )
            )
        writer.commit()
        with index.writing() as conn:
            # One changed again meanwhile has another number, and stays.
            conn.executemany(
                "DELETE FROM word_changes WHERE note_id = ? AND number = ?",
                [(row["note_id"], row["number"]) for row in rows],
            )
            conn.execute(
                "UPDATE word_index SET generation = generation + 1,"
                " slack = max(slack, ?), average = max(average, ?) WHERE name = ?",
                (slack, average, state["name"]),
            )
        writer.wait_merging_threads()
        return True

    def _add_known(self, state: sqlite3.Row, words: set[str]) -> None:
        """Adds those of `words` that the list of words doesn't have."""
        folder = self.folder / state["name"] / _KNOWN
        if state["generation"] == 0:
            folder.mkdir(exist_ok=True)
            known = tantivy.Index(_KNOWN_SCHEMA, path=str(folder))
        else:
            known = tantivy.Index.open(str(folder))
        searcher = known.searcher()
        new = [
            word
            for word in sorted(words)
            if _is_kept(word) and not searcher.doc_freq("word", word)
        ]
        if not new:
            return
        writer = known.writer(_WRITER_BYTES, 1)
        for word in new:
            writer.add_document(tantivy.Document(word=word))
        writer.commit()
        writer.wait_merging_threads()


def _is_kept(word: str) -> bool:
    return word.isalpha() and len(word) <= _LONGEST_KEPT


def words_folder(index_path: Path) -> Path:
    return Path(f"{index_path}-words")


def _state(conn: sqlite3.Connection) -> sqlite3.Row | None:
    state: sqlite3.Row | None = conn.execute("SELECT * FROM word_index").fetchone()
    return state


def _usable(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The state, when searches can use the folder."""
    state = _state(conn)
    if state is None or not state["ready"] or state["version"] != _VERSION:
        return None
    return state


def _mark_ready(index: IndexFile, name: str) -> None:
    with index.writing() as conn:
        conn.execute("UPDATE word_index SET ready = 1 WHERE name = ?", (name,))


class _Pool:
    """The notes scored so far, of those a search is about."""

    def __init__(self, limit: int, most: int, replaced: dict[int, int]) -> None:
        self.scores: dict[int, float] = {}
        self._limit = limit
        self._most = most
        # Those the search is about, with whether another note replaced them. Such
        # come after all others.
        self.replaced = replaced
        # The best `limit` of the others, with the lowest first.
        self._best: list[float] = []

    @property
    def is_full(self) -> bool:
        """Whether some may have been left out: SQLite has to be asked."""
        return len(self.scores) >= self._most

    def wants(self, number: int) -> bool:
        return number in self.replaced and number not in self.scores

    def add(self, number: int, score: float) -> None:
        if not self.wants(number):
            return
        self.scores[number] = score
        if not self.replaced[number]:
            heapq.heappush(self._best, score)
            if len(self._best) > self._limit:
                heapq.heappop(self._best)

    def is_above(self, score: float) -> bool:
        """Whether a note with at most this score can't be among the best."""
        return len(self._best) == self._limit and self._best[0] > score


class _Folder:
    """The folder as one search reads it, with the notes that changed since."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        opened: _Opened,
        changed: Mapping[int, Note | None],
        state: sqlite3.Row,
    ) -> None:
        self.conn = conn
        self.opened = opened
        self.searcher = opened.searcher
        self.changed = changed
        self.state = state

    def having(self, word: Word) -> int:
        """How many notes have `word`."""
        having = self.opened.having.get(word.entry)
        if having is None:
            # `doc_freq` also counts notes that were deleted.
            having = self._count(self.term(word))
            self.opened.having[word.entry] = having
        if self.changed:
            as_it_was = tantivy.Query.boolean_query(
                [
                    (tantivy.Occur.Must, self.term(word)),
                    (tantivy.Occur.Must, self._with_numbers(list(self.changed))),
                ]
            )
            having -= self._count(as_it_was)
        return having + sum(
            1
            for note in self.changed.values()
            if note is not None and word.times_in(note.counts)
        )

    def near(self, stem: str, most: int) -> set[str] | None:
        """Every word at most `most` letters away from `stem`, and maybe others.
        None when there are too many."""
        query = tantivy.Query.fuzzy_term_query(
            _KNOWN_SCHEMA, "word", stem, distance=most, transposition_cost_one=True
        )
        known = self.opened.known
        hits = known.search(query, _MOST_NEAR, count=False).hits
        if len(hits) == _MOST_NEAR:
            return None
        words = {str(known.doc(address)["word"][0]) for _, address in hits}
        for note in self.changed.values():
            if note is not None:
                words.update(
                    word
                    for word in note.words
                    if _is_kept(word)
                    and abs(len(word) - len(stem)) <= most
                    and distance(stem, word, most) <= most
                )
        return words

    def _count(self, query: tantivy.Query) -> int:
        found: Any = self.searcher.search(query, 1, count=True)
        count: int = found.count
        return count

    @staticmethod
    def _with_numbers(numbers: list[int]) -> tantivy.Query:
        return tantivy.Query.term_set_query(_SCHEMA, "id", numbers)

    @staticmethod
    def term(word: Word) -> tantivy.Query:
        return tantivy.Query.term_query(_SCHEMA, "words", word.entry, "freq")

    def notes(self, numbers: list[int]) -> dict[int, Note]:
        """Those of `numbers` that are there, as they are now."""
        found = {number: self.changed.get(number) for number in numbers}
        notes = {number: note for number, note in found.items() if note is not None}
        same = [number for number in numbers if number not in self.changed]
        if same:
            query = self._with_numbers(same)
            hits = self.searcher.search(query, len(same), count=False).hits
            for number, (_, address) in self.numbers_of(hits).items():
                notes[number] = self.note_at(address)
        return notes

    def numbers_of(
        self, hits: list[tuple[Any, tantivy.DocAddress]]
    ) -> dict[int, tuple[float, tantivy.DocAddress]]:
        """The notes of `hits`, in their order, by number, each with its score there.
        Without those that changed since."""
        addresses = [address for _, address in hits]
        numbers: list[Any] = self.searcher.fast_field_values("id", addresses)
        return {
            number: hit
            for number, hit in zip(numbers, hits, strict=True)
            if number not in self.changed
        }

    def note_at(self, address: tantivy.DocAddress) -> Note:
        [kept] = self.searcher.doc(address)["note"]
        text = bytes(kept).decode()
        start = text.index("\n")
        return Note(int(text[:start]), text[start:])


class _Search:  # pylint: disable=too-many-instance-attributes
    """One search of the folder."""

    def __init__(
        self, folder: _Folder, groups: list[list[Word | _Phrase]], every: bool
    ) -> None:
        self._folder = folder
        # Whether Tantivy counts so many short notes that are gone that it is slow.
        self.is_behind = False
        self._groups = groups
        self._every = every
        self._notes, self._average = totals(folder.conn)
        # Of the notes read so far.
        self._scores: dict[int, float] = {}
        # Those with a word of every group.
        self._with_every: set[int] = set()
        # How many notes have each word, together.
        self._having = 0
        self._idf = {
            word: self._idf_of(word)
            for group in groups
            for word in group
            if isinstance(word, Word)
        }

    def _idf_of(self, word: Word) -> float:
        having = self._folder.having(word)
        self._having += having
        idf = math.log((self._notes - having + 0.5) / (having + 0.5))
        return idf if idf > 0 else LEAST_IDF

    def rows(
        self,
        limit: int,
        scope: NoteScope,
        keeps: Callable[[list[str]], bool] | None,
    ) -> list[dict[str, Any]] | None:
        # Not left to Tantivy: it doesn't have these as they are now, or doesn't know
        # that they have a phrase.
        apart = {
            number: note
            for number, note in self._folder.changed.items()
            if note is not None and self._matches(note)
        }
        spent = max(_LEAST_SPENT, self._having * _SPENT_A_NOTE)
        most_scored = int(spent / (len(self._idf) + 4))
        with_phrase = self._with_phrase()
        if len(with_phrase) > most_scored * _FOR_PHRASES:
            return None
        apart |= self._folder.notes(with_phrase)
        in_scope = functools.partial(self._in_scope, scope=scope, keeps=keeps)
        # Those that changed are read already.
        most_scored += len(self._folder.changed)
        most = min(limit + _SPARE + len(apart), _MOST_PROPOSED)
        while True:
            pool = _Pool(limit, most_scored, in_scope(list(apart)))
            for number, note in apart.items():
                pool.add(number, self._score(number, note))
            done = self._add_best(pool, most, in_scope)
            if done is None or pool.is_full:
                return None
            if not done and most == _MOST_PROPOSED:
                return None
            if done:
                return self._rows_of(pool.scores)[:limit]
            # A filter dropped many, or many score the same. As many more as that
            # calls for.
            kept = sum(not replaced for replaced in pool.replaced.values())
            most = max(most * limit * 2 // max(kept, 1), most * 3)
            most = min(most, _MOST_PROPOSED)

    def _add_best(
        self, pool: _Pool, most: int, in_scope: Callable[[list[int]], dict[int, int]]
    ) -> bool | None:
        """Adds what the folder has to `pool`, from the first `most` notes it
        proposes. Whether the best are all there; None when it can't say."""
        if not self._idf:
            # Only phrases.
            return True
        hits = self._folder.searcher.search(self._query(), most, count=False).hits
        if not hits:
            return True
        highest = self._highest(hits[0][1])
        if highest is None:
            return None
        slack: float = self._folder.state["slack"]
        settled = self._score_all(hits, pool, in_scope, highest * min(slack, _FIRM))
        if settled and slack > _FIRM:
            # That holds for all but the loose ones.
            query = self._query(_LOOSE)
            hits = self._folder.searcher.search(query, most, count=False).hits
            settled = self._score_all(hits, pool, in_scope, highest * slack)
        # Without more to propose, it went through them all.
        return settled or len(hits) < most

    def _highest(self, address: tantivy.DocAddress) -> float | None:
        """How many times Tantivy's score the real one of a note with the right
        length can be. `address` is of a note that was found."""
        if not self._folder.opened.averages:
            explanation = (
                self._query().explain(self._folder.searcher, address).to_json()
            )
            average = _average_in(json.loads(explanation))
            if average is None:
                return None
            self._folder.opened.averages.append(average)
        average = self._folder.opened.averages[0]
        self.is_behind = self._folder.state["average"] > average * _MOST_BEHIND
        if _lost_slack(self._folder.state, average):
            return None
        return max(1.0, self._average / average) * _ROUNDING

    def _score_all(
        self,
        hits: list[tuple[Any, tantivy.DocAddress]],
        pool: _Pool,
        in_scope: Callable[[list[int]], dict[int, int]],
        highest: float,
    ) -> bool:
        """Adds those of `hits` to `pool`, until none can be among its best any more.
        Whether it came to that."""
        found = self._folder.numbers_of(hits)
        pool.replaced |= in_scope(list(found))
        for number, (score, address) in found.items():
            if pool.is_above(score * highest):
                return True
            if pool.is_full:
                return False
            if pool.wants(number):
                if number not in self._scores:
                    self._scores[number] = self._score(
                        number, self._folder.note_at(address)
                    )
                pool.add(number, self._scores[number])
        return False

    def _query(self, only: str | None = None) -> tantivy.Query:
        """The groups, each word weighted so that Tantivy's score is SQLite's. With
        `only`, for the notes that have this entry."""
        every = tantivy.Occur.Must if self._every else tantivy.Occur.Should
        parts = []
        for group in self._groups:
            words = [
                (tantivy.Occur.Should, self._weighted(word))
                for word in group
                if isinstance(word, Word)
            ]
            if self._every:
                parts.append((every, tantivy.Query.boolean_query(words)))
            else:
                parts += words
        query = tantivy.Query.boolean_query(parts)
        if only is None:
            return query
        has = tantivy.Query.term_query(_SCHEMA, "words", only, "basic")
        return tantivy.Query.boolean_query(
            [
                (tantivy.Occur.Must, query),
                (tantivy.Occur.Must, tantivy.Query.const_score_query(has, 0.0)),
            ]
        )

    def _weighted(self, word: Word) -> tantivy.Query:
        having = self._folder.searcher.doc_freq("words", word.entry)
        others = max(self._folder.searcher.num_docs - having, 0)
        theirs = math.log(1 + (others + 0.5) / (having + 0.5))
        return tantivy.Query.boost_query(
            self._folder.term(word), self._idf[word] / theirs
        )

    def _with_phrase(self) -> list[int]:
        """The notes that have a phrase that is looked for."""
        numbers = {
            number: None
            for group in self._groups
            for phrase in group
            if isinstance(phrase, _Phrase)
            for number in phrase.scores
        }
        return list(numbers)

    def _matches(self, note: Note) -> bool:
        """Whether it is found by single words."""
        having = (
            any(isinstance(word, Word) and word.times_in(note.counts) for word in group)
            for group in self._groups
        )
        return all(having) if self._every else any(having)

    def _score(self, number: int, note: Note) -> float:
        damping = damping_of(note.length, self._average)
        score = 0.0
        every = True
        # In SQLite's order, or two that score the same there might not here.
        for group in self._groups:
            found = 0
            for word in group:
                if isinstance(word, _Phrase):
                    score += word.scores.get(number, 0.0)
                    continue
                times = word.times_in(note.counts)
                found += times
                score += self._idf[word] * ((times * (K1 + 1)) / (times + damping))
            every = every and found > 0
        if every:
            self._with_every.add(number)
        return score

    def _in_scope(
        self,
        numbers: list[int],
        scope: NoteScope,
        keeps: Callable[[list[str]], bool] | None,
    ) -> dict[int, int]:
        """Those of `numbers` that the search is about, with whether another note
        replaced them."""
        if not numbers:
            return {}
        where, params = scope.where(few=True)
        rows = read_rows(
            self._folder.conn,
            f"SELECT id, tags, {_REPLACED} AS replaced"
            # CROSS JOIN: from these notes on, never from those a filter keeps.
            " FROM (SELECT value AS number FROM json_each(:numbers))"
            " CROSS JOIN notes ON id = number"
            f" WHERE {where}",  # noqa: S608 -- fixed clauses
            {**params, "numbers": json.dumps(numbers)},
        )
        return {
            row["id"]: row["replaced"]
            for row in rows
            if keeps is None or keeps(json.loads(row["tags"]))
        }

    def _rows_of(self, scores: Mapping[int, float]) -> list[dict[str, Any]]:
        rows = read_rows(
            self._folder.conn,
            "SELECT id, path, title, tags, created, updated, description, mtime,"
            f" {_REPLACED} AS replaced"
            " FROM notes WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(scores)),),
        )
        phrases = any(
            isinstance(word, _Phrase) for group in self._groups for word in group
        )
        for row in rows:
            row["rank_score"] = -scores[row["id"]]
            # Which notes have a phrase, only SQLite knows. An id is one too.
            if not phrases:
                row["has_every_word"] = row["id"] in self._with_every
        # As `_RANKED_SEARCH` of `db.py` orders them.
        rows.sort(key=lambda row: row["path"])
        rows.sort(key=lambda row: row["mtime"], reverse=True)
        rows.sort(key=lambda row: row["updated"] or "", reverse=True)
        rows.sort(key=lambda row: (row["replaced"], row["rank_score"]))
        return rows
