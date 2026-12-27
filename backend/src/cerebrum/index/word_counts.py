"""A note as its words and how often each is there, split and scored as SQLite's
FTS5 does: what the word index keeps of it (`word_index.py`)."""

from __future__ import annotations

import functools
import sqlite3
import threading
from collections.abc import Sequence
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


class Splitter(threading.local):
    """Splits text into words as `notes_fts` does. One for each thread."""

    def __init__(self) -> None:
        self._own = sqlite3.connect(":memory:", isolation_level=None)
        self._own.row_factory = sqlite3.Row
        self._own.execute(
            "CREATE VIRTUAL TABLE own USING"
            " fts5(title, body, tokenize='porter', content='')"
        )
        self._own.execute(
            "CREATE VIRTUAL TABLE own_words USING fts5vocab(own, instance)"
        )

    def notes(self, texts: Sequence[tuple[int, str, str]]) -> dict[int, Note]:
        self._own.execute("BEGIN")
        self._own.executemany(
            "INSERT INTO own (rowid, title, body) VALUES (?, ?, ?)", texts
        )
        self._own.execute("COMMIT")
        notes = {
            row["doc"]: Note(row["length"], row["counts"])
            for row in self._own.execute(_COUNTS)
        }
        self._own.execute("INSERT INTO own (own) VALUES ('delete-all')")
        return {number: notes.get(number, Note(0, "\n")) for number, _, _ in texts}

    def words(self, text: str) -> list[str]:
        self._own.execute(
            "INSERT INTO own (rowid, title, body) VALUES (1, '', ?)", (text,)
        )
        found = self._own.execute(
            "SELECT term FROM own_words ORDER BY offset"
        ).fetchall()
        self._own.execute("INSERT INTO own (own) VALUES ('delete-all')")
        return [row["term"] for row in found]


splitter = Splitter()


@functools.lru_cache(maxsize=10_000)
def stems_of(text: str) -> tuple[str, ...]:
    return tuple(splitter.words(text))
