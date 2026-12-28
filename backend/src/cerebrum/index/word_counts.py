"""A note as its words and how often each is there, split and scored as SQLite's
FTS5 does: what the word index keeps of it (`word_index.py`)."""

from __future__ import annotations

import functools
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

# `bm25` of SQLite, whose title weight `db.py` gives.
TITLE_WEIGHT = 5
K1 = 1.2
_B = 0.75
LEAST_IDF = 1e-6
_COUNTS = f"""
    SELECT doc, sum(times) AS length,
           char(10) || group_concat(term || ' ' || weight, char(10)) || char(10)
               AS counts
    FROM (SELECT doc, term, count(*) AS times,
                 sum(CASE col WHEN 'title' THEN {TITLE_WEIGHT} ELSE 1 END) AS weight
          FROM own_words GROUP BY doc, term ORDER BY doc, term)
    GROUP BY doc
"""  # noqa: S608 -- a number of this file


@dataclass(frozen=True)
class Note:
    """A note as it is scored: its number of words, and each word with how often
    it is there, title ones counting more, sorted, one on each line."""

    length: int
    counts: str

    @property
    def words(self) -> list[str]:
        return [line.rpartition(" ")[0] for line in self.counts.split("\n")[1:-1]]


@dataclass(frozen=True)
class Word:
    """One word of a query as the index has it."""

    stem: str
    starts: bool

    @property
    def entry(self) -> str:
        return self.stem if self.starts else f"={self.stem}"

    def times_in(self, counts: str) -> int:
        wanted = f"\n{self.stem}" if self.starts else f"\n{self.stem} "
        times, at = 0, counts.find(wanted)
        while at >= 0:
            end = counts.index("\n", at + 1)
            times += int(counts[counts.rindex(" ", at, end) + 1 : end])
            # Sorted, so the others with this beginning follow.
            at = end if self.starts and counts.startswith(wanted, end) else -1
        return times


def damping_of(length: float, average: float) -> float:
    """What `bm25` adds below the line for the length of a note."""
    return K1 * (1 - _B + _B * length / average)


class SplitterError(sqlite3.Error):
    """The words of a text could not be told, as when the disk for temporary files
    is full. Nothing is wrong with the index."""


class Splitter(threading.local):
    """Splits text into words as `notes_fts` does. One for each thread."""

    def __init__(self) -> None:
        self._begin()

    def _begin(self) -> None:
        self._own = sqlite3.connect(":memory:", isolation_level=None)
        self._own.row_factory = sqlite3.Row
        self._own.execute(
            "CREATE VIRTUAL TABLE own USING"
            " fts5(title, body, tokenize='porter', content='')"
        )
        self._own.execute(
            "CREATE VIRTUAL TABLE own_words USING fts5vocab(own, instance)"
        )

    @contextmanager
    def _emptied(self) -> Iterator[None]:
        """Leaves nothing for the next text, which can be of another vault."""
        try:
            yield
            self._own.execute("INSERT INTO own (own) VALUES ('delete-all')")
        except BaseException as exc:
            self._own.close()
            self._begin()
            if isinstance(exc, sqlite3.Error):
                raise SplitterError(str(exc)) from exc
            raise

    def notes(self, texts: Sequence[tuple[int, str, str]]) -> dict[int, Note]:
        with self._emptied():
            self._own.execute("BEGIN")
            self._own.executemany(
                "INSERT INTO own (rowid, title, body) VALUES (?, ?, ?)", texts
            )
            self._own.execute("COMMIT")
            notes = {
                row["doc"]: Note(row["length"], row["counts"])
                for row in self._own.execute(_COUNTS)
            }
        return {number: notes.get(number, Note(0, "\n")) for number, _, _ in texts}

    def words(self, text: str) -> list[str]:
        with self._emptied():
            self._own.execute(
                "INSERT INTO own (rowid, title, body) VALUES (1, '', ?)", (text,)
            )
            found = self._own.execute(
                "SELECT term FROM own_words ORDER BY offset"
            ).fetchall()
        return [row["term"] for row in found]


splitter = Splitter()


@functools.lru_cache(maxsize=10_000)
def stems_of(text: str) -> tuple[str, ...]:
    return tuple(splitter.words(text))


def totals(conn: sqlite3.Connection) -> tuple[int, float]:
    """The number of notes in `notes_fts` and their average length in words, as FTS5
    keeps them for `bm25`: a row of numbers, in 7 bits a byte."""
    [block] = conn.execute("SELECT block FROM notes_fts_data WHERE id = 1").fetchone()
    numbers, value = [], 0
    for byte in block:
        value = value << 7 | byte & 0x7F
        if byte < 0x80:
            numbers.append(value)
            value = 0
    # No numbers at all before the first note.
    notes, *words = numbers or [0]
    return notes, max(sum(words), 1) / max(notes, 1)


def distance(one: str, other: str, most: int) -> int:
    """How many letters to add, drop, change or swap with the next one to get
    from `one` to `other`; anything above `most` when it is more than that."""
    # Every letter that only one of them has costs at least half a change.
    if len(set(one) ^ set(other)) > 2 * most:
        return most + 1
    before: list[int] = []
    row = list(range(len(other) + 1))
    for i, letter in enumerate(one, start=1):
        older, before, row = before, row, [i]
        for j, wanted in enumerate(other, start=1):
            cost = min(before[j] + 1, row[-1] + 1, before[j - 1] + (letter != wanted))
            if i > 1 and j > 1 and letter == other[j - 2] and one[i - 2] == wanted:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > most:
            return most + 1
    return row[-1]
