"""The index as a file that several threads and processes use at once."""

from __future__ import annotations

import multiprocessing
import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from cerebrum.index.db import (
    add_note_written_hook,
    connect,
    connect_in_memory,
    list_notes,
    remove_note_written_hook,
)
from cerebrum.index.index_file import MOST_READERS, IndexFile, _Turns, read_rows
from cerebrum.index.indexer import rebuild_index, upsert_note
from tests.index_support import index_sql

_SPAWN = multiprocessing.get_context("spawn")
_ADD = "INSERT INTO note_problems VALUES (?, '', '')"
_COUNT = "SELECT count(*) FROM note_problems"


@pytest.fixture
def file(tmp_path: Path) -> Path:
    return tmp_path / "index.sqlite3"


@pytest.fixture
def index(file: Path) -> Iterator[IndexFile]:
    with closing(connect(file)) as opened:
        yield opened


def _count(index: IndexFile) -> int:
    with index.reading() as conn:
        return int(conn.execute(_COUNT).fetchone()[0])


def test_reads_run_at_the_same_time_and_beside_a_write(index: IndexFile) -> None:
    together = threading.Barrier(4, timeout=10)
    counted: list[int] = []

    def read() -> None:
        with index.reading() as conn:
            together.wait()
            counted.append(conn.execute(_COUNT).fetchone()[0])

    readers = [threading.Thread(target=read) for _ in range(3)]
    with index.writing() as conn:
        conn.execute(_ADD, ("a.md",))
        for reader in readers:
            reader.start()
        together.wait()
        for reader in readers:
            reader.join()
    # What is still being written is not there yet.
    assert counted == [0, 0, 0]
    assert _count(index) == 1


def test_a_read_sees_one_moment(index: IndexFile) -> None:
    with index.reading() as conn:
        assert conn.execute(_COUNT).fetchone()[0] == 0
        writer = threading.Thread(target=index_sql, args=(index, _ADD, ("a.md",)))
        writer.start()
        writer.join()
        assert conn.execute(_COUNT).fetchone()[0] == 0
    assert _count(index) == 1


def test_a_write_that_fails_is_undone(index: IndexFile) -> None:
    with pytest.raises(sqlite3.IntegrityError), index.writing() as conn:
        conn.execute(_ADD, ("a.md",))
        conn.execute(_ADD, ("a.md",))
    assert _count(index) == 0
    index_sql(index, _ADD, ("a.md",))
    assert _count(index) == 1


def test_reading_cannot_write(index: IndexFile) -> None:
    with pytest.raises(sqlite3.OperationalError), index.reading() as conn:
        conn.execute(_ADD, ("a.md",))
    assert _count(index) == 0


def test_more_reads_than_may_run_at_once_all_get_their_turn(index: IndexFile) -> None:
    counted: list[int] = []
    readers = [
        threading.Thread(target=lambda: counted.append(_count(index)))
        for _ in range(4 * MOST_READERS)
    ]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert counted == [0] * len(readers)


def test_waiting_turns_go_in_the_order_they_came() -> None:
    turns, order = _Turns(1), []

    def wait(number: int) -> None:
        with turns.turn():
            order.append(number)

    waiting = [threading.Thread(target=wait, args=(number,)) for number in range(8)]
    with turns.turn():
        for number, thread in enumerate(waiting, start=1):
            thread.start()
            while len(turns._waiting) < number:  # pylint: disable=protected-access
                time.sleep(0.001)
    # One that comes now does not go before them.
    wait(8)
    for thread in waiting:
        thread.join(10)
    assert order == list(range(9))


def test_rows_come_as_they_are_stored(index: IndexFile) -> None:
    text = 'a "quote", a \\ and \x02 marks, é 漢 🙂\nline'
    with index.reading() as conn:
        rows = read_rows(
            conn,
            "SELECT ? AS text, 7 AS number, 0.25 AS part, NULL AS missing"
            " UNION ALL SELECT 'b', -1, 1e-9, ''",
            (text,),
        )
        none = read_rows(conn, "SELECT path, error FROM note_problems")
        limited = read_rows(
            conn,
            "SELECT value AS n FROM json_each(:list) ORDER BY n DESC LIMIT 2",
            {"list": "[1, 3, 2]"},
        )
    assert rows == [
        {"text": text, "number": 7, "part": 0.25, "missing": None},
        {"text": "b", "number": -1, "part": 1e-9, "missing": ""},
    ]
    assert none == []
    assert [row["n"] for row in limited] == [3, 2]


def test_an_index_in_memory_is_read_and_written_too() -> None:
    with closing(connect_in_memory()) as index:
        index_sql(index, _ADD, ("a.md",))
        assert _count(index) == 1


def test_closing_lets_a_running_read_end(file: Path) -> None:
    index = connect(file)
    index_sql(index, _ADD, ("a.md",))
    with index.reading() as conn:
        index.close()
        assert conn.execute(_COUNT).fetchone()[0] == 1
    for block in (index.reading, index.writing):
        with pytest.raises(sqlite3.ProgrammingError), block():
            pass


@pytest.mark.parametrize("replaced", [False, True])
def test_a_file_deleted_under_the_server_is_not_made_again(
    index: IndexFile, file: Path, replaced: bool
) -> None:
    """As when a vault is removed while a request still reads it, and one made
    again under its name."""
    index_sql(index, _ADD, ("a.md",))
    for part in file.parent.iterdir():
        part.unlink()
    if replaced:
        with closing(sqlite3.connect(file)) as other:
            other.execute("CREATE TABLE another (id)")
    # No connection is open for reading yet, and two are wanted at once.
    assert _count(index) == 1
    assert _count(index) == 1
    assert file.exists() is replaced


def test_a_note_is_there_when_the_worker_is_told(vault: Path, index: IndexFile) -> None:
    """The embedding worker looks at once, and sleeps when it finds nothing."""
    seen: list[list[str]] = []

    def look() -> None:
        seen.append([note.path for note in list_notes(index)])

    (vault / "a.md").write_text("one", encoding="utf-8")
    (vault / "b.md").write_text("two", encoding="utf-8")
    add_note_written_hook(look)
    try:
        upsert_note(index, vault, "a.md")
        rebuild_index(index, vault)
    finally:
        remove_note_written_hook(look)
    assert seen == [["a.md"], ["a.md", "b.md"]]


# Several processes.


def _open_and_add(file: Path, start: object, many: int) -> None:
    start.wait()  # type: ignore[attr-defined]
    with closing(connect(file)) as index:
        for number in range(many):
            with index.writing() as conn:
                # Read, then written: lost if another write came between.
                [count] = conn.execute(_COUNT).fetchone()
                conn.execute(_ADD, (f"{count:06}",))
            index_sql(index, "UPDATE note_problems SET error = ?", (str(number),))
            assert _count(index) > number


def test_processes_open_a_new_index_at_once_and_lose_no_write(file: Path) -> None:
    processes, many = 6, 40
    start = _SPAWN.Barrier(processes)
    running = [
        _SPAWN.Process(target=_open_and_add, args=(file, start, many))
        for _ in range(processes)
    ]
    for process in running:
        process.start()
    for process in running:
        process.join(60)
    assert [process.exitcode for process in running] == [0] * processes
    with closing(connect(file)) as index:
        assert _count(index) == processes * many
        assert index_sql(index, "PRAGMA integrity_check").fetchone()[0] == "ok"


def _die_while_writing(file: Path) -> None:
    with connect(file).writing() as conn:
        conn.execute(_ADD, ("half.md",))
        os._exit(1)


def test_a_process_that_dies_while_writing_blocks_nobody(
    index: IndexFile, file: Path
) -> None:
    index_sql(index, _ADD, ("a.md",))
    dying = _SPAWN.Process(target=_die_while_writing, args=(file,))
    dying.start()
    dying.join(30)
    assert dying.exitcode == 1
    assert _count(index) == 1
    index_sql(index, _ADD, ("b.md",))
    assert _count(index) == 2
