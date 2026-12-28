"""SQL straight on an index, for tests that look at its tables or change them
behind the server's back."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from cerebrum.index.index_file import IndexFile


class Result(list[sqlite3.Row]):
    """The rows, asked for as from a cursor."""

    def fetchone(self) -> Any:
        return self[0] if self else None

    def fetchall(self) -> list[sqlite3.Row]:
        return self


def index_sql(index: IndexFile, sql: str, params: Any = ()) -> Result:
    """One statement, kept at once."""
    with index.writing() as conn:
        return Result(conn.execute(sql, params))


def index_sql_many(index: IndexFile, sql: str, rows: Any) -> None:
    with index.writing() as conn:
        conn.executemany(sql, rows)


@contextmanager
def written_sql(index: IndexFile) -> Iterator[list[str]]:
    """The SQL of the writes made in the block, filled as they run."""
    statements: list[str] = []
    writer = index._writer  # pylint: disable=protected-access
    writer.set_trace_callback(statements.append)
    try:
        yield statements
    finally:
        writer.set_trace_callback(None)
