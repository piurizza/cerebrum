"""The index as a file that several threads and processes use at once."""

from __future__ import annotations

import functools
import multiprocessing
import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from cerebrum.index import db, index_file
from cerebrum.index.db import (
    add_note_written_hook,
    connect,
    connect_in_memory,
    list_notes,
    parse_for,
    remove_note_written_hook,
)
from cerebrum.index.index_file import MOST_READERS, IndexFile, _Turns, read_rows
from cerebrum.index.indexer import rebuild_index, upsert_note
from tests.index_support import index_sql, index_sql_many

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


def test_nobody_is_let_in_until_the_block_ends() -> None:
    turns, order = _Turns(2), []

    def enter() -> None:
        with turns.turn():
            order.append("in")

    with turns.nobody(1) as alone:
        assert alone
    with turns.turn(), turns.nobody(0.01) as alone:
        assert not alone
    late = threading.Thread(target=enter)
    with turns.nobody(1) as alone:
        assert alone
        late.start()
        late.join(0.05)
        order.append("alone")
    late.join(10)
    assert order == ["alone", "in"]
    # Every place is free again.
    with turns.turn(), turns.turn():
        pass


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


def test_a_filter_leaves_no_old_view_behind(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    index_sql_many(
        index,
        "INSERT INTO properties (source_path, key, text) VALUES (?, 'status', 'open')",
        [(f"{number}.md",) for number in range(500)],
    )
    seen: list[int] = []
    give_back = index._give_back  # pylint: disable=protected-access

    def used_at_once_by_another(conn: sqlite3.Connection) -> None:
        index_sql(index, _ADD, (f"{len(seen)}.md",))
        seen.append(conn.execute(_COUNT).fetchone()[0])
        give_back(conn)

    monkeypatch.setattr(index, "_give_back", used_at_once_by_another)
    parse_for(index, "status:open")
    assert seen == [1]


def test_the_log_stays_short_while_reads_overlap(
    index: IndexFile, file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_file, "LONG_LOG_BYTES", 200_000)
    log = Path(f"{file}-wal")
    stop, longest = threading.Event(), 0

    def read(pause: float) -> None:
        time.sleep(pause)
        while not stop.is_set():
            with index.reading() as conn:
                conn.execute(_COUNT).fetchone()
                time.sleep(0.02)

    readers = [threading.Thread(target=read, args=(n * 0.007,)) for n in range(3)]
    for reader in readers:
        reader.start()
    try:
        for number in range(150):
            index_sql(index, _ADD, (f"{number}{'x' * 20_000}",))
            longest = max(longest, log.stat().st_size)
    finally:
        stop.set()
        for reader in readers:
            reader.join()
    assert _count(index) == 150
    assert longest < 400_000


def test_a_long_read_holds_a_write_up_only_once(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_file, "LONG_LOG_BYTES", 1)
    monkeypatch.setattr(index_file, "_LOG_WAIT_SECONDS", 0.2)
    with index.reading() as conn:
        assert conn.execute(_COUNT).fetchone()[0] == 0
        index_sql(index, _ADD, ("a.md",))
        started = time.monotonic()
        for number in range(20):
            index_sql(index, _ADD, (f"{number}.md",))
        assert time.monotonic() - started < 2
    assert _count(index) == 21


def test_reads_do_not_wait_for_a_long_write_when_the_log_is_long(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    index_sql(index, _ADD, ("a.md",))
    monkeypatch.setattr(index_file, "LONG_LOG_BYTES", 1)
    writing, end = threading.Event(), threading.Event()

    def write() -> None:
        with index.writing():
            writing.set()
            end.wait(10)

    long_write = threading.Thread(target=write)
    long_write.start()
    writing.wait(10)
    # What a save does that ended just before the long write began.
    emptying = threading.Thread(target=index._empty_long_log)  # pylint: disable=protected-access
    emptying.start()
    time.sleep(0.05)
    started = time.monotonic()
    assert _count(index) == 1
    assert time.monotonic() - started < 2
    end.set()
    long_write.join(10)
    emptying.join(10)


def test_the_log_is_tried_again_at_once_when_another_save_empties_it(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_file, "LONG_LOG_BYTES", 1)
    with index._emptying:  # pylint: disable=protected-access
        index_sql(index, _ADD, ("a.md",))
    assert index._log_again_at == 0  # pylint: disable=protected-access


def test_a_save_is_kept_when_its_log_cannot_be_emptied(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_file, "LONG_LOG_BYTES", 1)
    writer = index._writer  # pylint: disable=protected-access
    with index.writing() as conn:
        conn.execute(_ADD, ("a.md",))
        real = index._empty_log  # pylint: disable=protected-access

        def denied() -> bool:
            writer.set_authorizer(lambda *_: sqlite3.SQLITE_DENY)
            try:
                return real()
            finally:
                writer.set_authorizer(None)

        monkeypatch.setattr(index, "_empty_log", denied)
    assert _count(index) == 1


def test_a_retired_index_keeps_no_connection_open(index: IndexFile) -> None:
    together = threading.Barrier(2, timeout=10)
    given: list[sqlite3.Connection] = []

    def read() -> None:
        with index.reading() as conn:
            given.append(conn)
            together.wait()

    readers = [threading.Thread(target=read) for _ in range(2)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    index.retire()
    for conn in given:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute(_COUNT)
    with index.reading() as later:
        assert later.execute(_COUNT).fetchone()[0] == 0
    with pytest.raises(sqlite3.ProgrammingError):
        later.execute(_COUNT)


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
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute(_COUNT)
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


def test_opening_tries_again_while_another_process_is_opening(
    file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
    refusals = [busy, busy]

    class Refused(sqlite3.Connection):
        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if "journal_mode" in sql and refusals:
                raise refusals.pop()
            return super().execute(sql, *args)

    monkeypatch.setattr(
        sqlite3, "connect", functools.partial(sqlite3.connect, factory=Refused)
    )
    with closing(connect(file)) as index:
        assert not refusals
        assert index_sql(index, "PRAGMA journal_mode").fetchone()[0] == "wal"


def test_an_old_index_is_replaced_in_one_go(
    file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(sqlite3.connect(file)) as other:
        other.execute("PRAGMA journal_mode = WAL")
        # As index version 4 had it, without `id`.
        other.execute("CREATE TABLE notes (path TEXT PRIMARY KEY, title TEXT)")
        seen: set[str] = set()
        statements = db._statements  # pylint: disable=protected-access

        def watched(script: str) -> Iterator[str]:
            for statement in statements(script):
                yield statement
                seen.update(
                    row[0] for row in other.execute("SELECT name FROM sqlite_master")
                )

        monkeypatch.setattr(db, "_statements", watched)
        with closing(connect(file)) as index:
            assert not list_notes(index)
    # Another process saw the old one, and nothing half made.
    assert seen == {"notes", "sqlite_autoindex_notes_1"}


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
