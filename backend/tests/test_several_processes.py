"""What has to hold when several server processes share the notes and the index."""

from __future__ import annotations

import contextlib
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.index import indexer
from cerebrum.index.db import connect, list_notes, search_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.index.own_moves import is_own, noted_in
from cerebrum.notes import file_lock, service
from cerebrum.notes.service import move_note, read_note, write_note
from cerebrum.settings import get_settings

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="only Linux has the locks"
)

_START = """
import sys, threading
from pathlib import Path
from cerebrum.index.own_moves import is_own, noted_in
from cerebrum.notes import file_lock
from cerebrum.notes.service import modify_note, move_note, write_note
vault, lock = Path(sys.argv[1]), Path(sys.argv[2])
assert file_lock.share(lock)
def together(*works):
    threads = [threading.Thread(target=work) for work in works]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
print("ready", flush=True)
sys.stdin.readline()
"""


@pytest.fixture(name="lock")
def lock_fixture(tmp_path: Path) -> Iterator[Path]:
    file = tmp_path / "data/notes.lock"
    yield file
    file_lock.unshare()


@contextlib.contextmanager
def _process(vault: Path, lock: Path, work: str) -> Iterator[subprocess.Popen[str]]:
    with subprocess.Popen(
        [sys.executable, "-c", _START + work, str(vault), str(lock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
            yield process
        finally:
            process.kill()


def _go(process: subprocess.Popen[str]) -> None:
    assert process.stdin is not None
    process.stdin.write("\n")
    process.stdin.flush()


def _together(vault: Path, lock: Path, work: str, processes: int = 4) -> list[str]:
    """What each of them printed."""
    with contextlib.ExitStack() as stack:
        running = [
            stack.enter_context(_process(vault, lock, work)) for _ in range(processes)
        ]
        for process in running:
            _go(process)
        said = [process.communicate(timeout=60)[0] for process in running]
        assert [process.returncode for process in running] == [0] * processes
    return said


def test_no_change_of_a_note_is_lost(vault: Path, lock: Path) -> None:
    write_note(vault, "a.md", "")
    work = """
import os
def add():
    for number in range(25):
        line = f"{os.getpid()} {threading.get_ident()} {number}\\n"
        modify_note(vault, "a.md", lambda text: text + line)
together(add, add, add)
"""
    _together(vault, lock, work)
    text = read_note(vault, "a.md").content
    lines = [line for line in text.splitlines() if line[:1].isdigit()]
    assert len(lines) == len(set(lines)) == 4 * 3 * 25


def test_only_one_makes_a_new_note(vault: Path, lock: Path) -> None:
    work = """
from cerebrum.notes.service import NoteAlreadyExistsError
for number in range(40):
    try:
        write_note(vault, f"{number}.md", "x", must_not_exist=True)
        print(number)
    except NoteAlreadyExistsError:
        pass
"""
    made = "".join(_together(vault, lock, work)).split()
    assert sorted(made, key=int) == [str(number) for number in range(40)]


def test_moves_that_cross_do_not_wait_for_each_other(vault: Path, lock: Path) -> None:
    """Each needs two locks. The system must not take it for a deadlock either."""
    for number in range(6):
        write_note(vault, f"{number}.md", f"[x]({(number + 1) % 6}.md)")
    work = """
import random
from cerebrum.notes.service import NoteAlreadyExistsError, NoteNotFoundError
def move():
    for _ in range(40):
        one, other = random.sample(range(9), 2)
        try:
            move_note(vault, f"{one}.md", f"{other}.md")
        except (NoteAlreadyExistsError, NoteNotFoundError):
            pass
together(move, move, move)
"""
    _together(vault, lock, work)
    assert len(list(vault.glob("*.md"))) == 6


def test_a_process_that_is_killed_holds_nothing(vault: Path, lock: Path) -> None:
    assert file_lock.share(lock)
    note = vault / "a.md"
    work = """
import time
with file_lock.file_lock(vault / "a.md"):
    print("has it", flush=True)
    time.sleep(60)
"""
    with _process(vault, lock, work) as process:
        _go(process)
        assert process.stdout is not None
        assert process.stdout.readline() == "has it\n"
        # Another note is free, this one isn't.
        with file_lock.file_lock(vault / "b.md"):
            pass
        os.kill(process.pid, signal.SIGSTOP)
        waited = time.monotonic()
        killer = subprocess.Popen(  # pylint: disable=consider-using-with
            ["sh", "-c", f"sleep 0.5; kill -9 {process.pid}"]
        )
        with file_lock.file_lock(note):
            assert time.monotonic() - waited > 0.4
        killer.wait()


def test_where_files_can_not_be_locked_one_process_still_works(
    vault: Path, lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_lock, "_WAIT_FOR", None)
    assert not file_lock.share(lock)
    write_note(vault, "a.md", "text")


def test_a_move_is_known_to_the_process_that_watches(
    vault: Path, db: IndexFile
) -> None:
    move = ("a.md", "b.md")
    noted = noted_in(db)
    with contextlib.suppress(OSError), noted(*move):
        raise OSError
    assert not is_own(db, move)
    write_note(vault, "a.md", "text")
    move_note(vault, *move, note_the_move=noted)
    assert is_own(db, move)
    # Only for a while.
    with db.writing() as conn:
        conn.execute("UPDATE own_moves SET at = at - 700")
    assert not is_own(db, move)


def test_a_scan_finishes_the_move_of_a_process_that_died(
    vault: Path, lock: Path, tmp_path: Path
) -> None:
    """It is killed once the note has moved, before the links to it are written."""
    file = tmp_path / "moves.sqlite3"
    db = connect(file)
    write_note(vault, "a.md", "text")
    for number in range(3):
        write_note(vault, f"n{number}.md", f"[a](a.md) and [[a]] {number}")
    indexer.rebuild_index(db, vault)
    file_lock.share(lock)
    work = f"""
import os
from cerebrum.index.index_file import IndexFile
from cerebrum.index.db import connect
from cerebrum.notes import service
service._retarget_other_notes = lambda *_: os._exit(9)
index = connect(Path({str(file)!r}))
move_note(vault, "a.md", "sub/b.md", note_the_move=noted_in(index))
"""
    with _process(vault, lock, work) as process:
        _go(process)
        assert process.wait(30) == 9
    assert (vault / "sub/b.md").is_file()
    # Maybe it is still at it.
    indexer.rebuild_index(db, vault)
    assert "(a.md)" in read_note(vault, "n0.md").content
    with db.writing() as conn:
        conn.execute("UPDATE unfinished_moves SET at = at - 61")
    indexer.rebuild_index(db, vault)
    for number in range(3):
        text = read_note(vault, f"n{number}.md").content
        assert f"[a](sub/b.md) and [[b]] {number}" in text, text
    with db.reading() as conn:
        assert not conn.execute("SELECT * FROM unfinished_moves").fetchall()
    db.close()


class _KilledError(BaseException):
    """Nothing handles it, as nothing does a kill."""


def _cut(vault: Path, db: IndexFile, move: tuple[str, str], relinked: int = 0) -> None:
    """Make `move` and leave it after `relinked` other notes, long enough ago."""
    write = service._write_raw  # pylint: disable=protected-access
    left = relinked

    def dying(path: Path, text: str) -> str:
        nonlocal left
        if not left:
            raise _KilledError
        left -= 1
        return write(path, text)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(service, "_write_raw", dying)
        with pytest.raises(_KilledError):
            move_note(vault, *move, note_the_move=noted_in(db))
    with db.writing() as conn:
        conn.execute("UPDATE unfinished_moves SET at = at - 61")


def _body(vault: Path, path: str) -> str:
    return read_note(vault, path).content.strip().splitlines()[-1]


def test_finishing_a_move_leaves_links_that_are_right(
    vault: Path, db: IndexFile
) -> None:
    write_note(vault, "a.md", "text")
    write_note(vault, "x/sub/b.md", "another")
    for name in ("n0.md", "n1.md"):
        write_note(vault, name, "[[a]]")
    _cut(vault, db, ("a.md", "sub/b.md"), relinked=1)
    done = {_body(vault, name) for name in ("n0.md", "n1.md")}
    assert done == {"[[a]]", "[[sub/b]]"}
    # And one that somebody wrote since.
    write_note(vault, "new.md", "[[sub/b]]")

    indexer.rebuild_index(db, vault)

    for name in ("n0.md", "n1.md", "new.md"):
        assert _body(vault, name) == "[[sub/b]]"


def test_an_unfinished_move_follows_the_note(vault: Path, db: IndexFile) -> None:
    write_note(vault, "a.md", "text")
    write_note(vault, "n.md", "[t](a.md) [[a]]")
    _cut(vault, db, ("a.md", "b.md"))
    # One that fails changes nothing about it.
    with contextlib.suppress(OSError), noted_in(db)("b.md", "d.md"):
        raise OSError
    move_note(vault, "b.md", "c.md", note_the_move=noted_in(db))

    indexer.rebuild_index(db, vault)

    assert _body(vault, "n.md") == "[t](c.md) [[c]]"


def test_a_stopped_scan_leaves_the_move_for_the_next(
    vault: Path, db: IndexFile
) -> None:
    write_note(vault, "a.md", "text")
    write_note(vault, "n.md", "[t](a.md)")
    _cut(vault, db, ("a.md", "b.md"))
    stop = threading.Event()
    stop.set()
    indexer.rebuild_index(db, vault, stop=stop)
    assert _body(vault, "n.md") == "[t](a.md)"
    indexer.rebuild_index(db, vault)
    assert _body(vault, "n.md") == "[t](b.md)"


def test_a_finished_move_is_not_finished_again(vault: Path, db: IndexFile) -> None:
    write_note(vault, "a.md", "text")
    move_note(vault, "a.md", "b.md", note_the_move=noted_in(db))
    with db.reading() as conn:
        assert not conn.execute("SELECT * FROM unfinished_moves").fetchall()


def test_an_older_text_does_not_come_back_to_the_index(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process saves and indexes the note between this one's look at the
    file and its write to the index."""
    write_note(vault, "a.md", "older")
    read = indexer._read_note  # pylint: disable=protected-access

    def slow(*args: object) -> object:
        note = read(*args)  # type: ignore[arg-type]
        with monkeypatch.context() as patched:
            patched.setattr(indexer, "_read_note", read)
            write_note(vault, "a.md", "the newer one")
            indexer.sync_note_in_index(db, vault, "a.md")
        monkeypatch.setattr(indexer, "_read_note", read)
        return note

    monkeypatch.setattr(indexer, "_read_note", slow)
    indexer.sync_note_in_index(db, vault, "a.md")
    assert search_notes(db, "newer")
    assert not search_notes(db, "older")


def test_a_note_made_again_stays_in_the_index(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    remove = indexer.remove_note

    def slow(index: IndexFile, path: str) -> None:
        write_note(vault, "a.md", "made again")
        indexer.upsert_note(index, vault, path)
        remove(index, path)

    monkeypatch.setattr(indexer, "remove_note", slow)
    indexer.sync_note_in_index(db, vault, "a.md")
    assert [note.path for note in list_notes(db)] == ["a.md"]


def test_moves_through_the_api_are_noted(authenticated_client: TestClient) -> None:
    client = authenticated_client
    assert client.put("/api/notes/old/a.md", content="x").is_success
    app = client.app
    assert isinstance(app, FastAPI)
    index = app.state.vaults[app.state.default_vault].index
    body = {"folder": "old", "new_folder": "new"}
    assert client.post("/api/folders/move", json=body).json()["moved"] == 1
    assert is_own(index, ("old/a.md", "new/a.md"))
    moved = client.post("/api/notes/new/a.md/move", json={"new_path": "b.md"})
    assert moved.is_success
    assert is_own(index, ("new/a.md", "b.md"))


def test_the_server_shares_its_lock(authenticated_client: TestClient) -> None:
    """Without that nothing here would hold."""
    lock = get_settings().auth_db_path.with_name("notes.lock")
    vault = get_settings().cerebrum_vault_path.resolve()
    work = """
import time
with file_lock.file_lock(vault / "a.md"):
    print("has it", flush=True)
    time.sleep(1)
    (vault / "a.md").write_text("from the other process")
"""
    with _process(vault, lock, work) as process:
        _go(process)
        assert process.stdout is not None
        assert process.stdout.readline() == "has it\n"
        new = {"X-Create-Only": "1"}
        answer = authenticated_client.put("/api/notes/a.md", content="x", headers=new)
    assert answer.status_code == 412, answer.text


def test_a_lock_that_is_held_outlives_unshare(vault: Path, lock: Path) -> None:
    assert file_lock.share(lock)
    with file_lock.file_lock(vault / "a.md"):
        file_lock.unshare()
        assert file_lock.share(lock)
        assert file_lock.share(lock)


def test_a_server_that_may_not_write_there_starts(
    vault: Path, lock: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lock.mkdir(parents=True)
    assert not file_lock.share(lock)
    assert "only one server process" in caplog.text
    lock.parent.joinpath("file").touch()
    assert not file_lock.share(lock.parent / "file/notes.lock")
    write_note(vault, "a.md", "text")


def test_a_move_the_index_could_not_take_is_known_here(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    move = ("a.md", "b.md")
    write_note(vault, "a.md", "text")
    with monkeypatch.context() as patched:

        def full() -> None:
            raise sqlite3.OperationalError("database or disk is full")

        patched.setattr(db, "writing", full)
        move_note(vault, *move, note_the_move=noted_in(db))
    assert is_own(db, move)
    # Back again by another program: the next one like ours isn't ours.
    assert not is_own(db, ("b.md", "a.md"))
    assert not is_own(db, move)


def test_a_move_back_the_index_could_not_take_ends_the_first(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "text")
    move_note(vault, "a.md", "b.md", note_the_move=noted_in(db))
    with monkeypatch.context() as patched:

        def full() -> None:
            raise sqlite3.OperationalError("database or disk is full")

        patched.setattr(db, "writing", full)
        move_note(vault, "b.md", "a.md", note_the_move=noted_in(db))
    # Now another program makes the first one.
    assert not is_own(db, ("a.md", "b.md"))
    assert not is_own(db, ("a.md", "b.md"))


def test_a_move_after_one_the_index_could_not_take_is_known(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "b.md", "text")
    with monkeypatch.context() as patched:

        def full() -> None:
            raise sqlite3.OperationalError("database or disk is full")

        patched.setattr(db, "writing", full)
        move_note(vault, "b.md", "a.md", note_the_move=noted_in(db))
    # Then back, by another process, which knows nothing of the first.
    with db.writing() as conn:
        conn.execute(
            "INSERT INTO own_moves (old, new, at) VALUES (?, ?, ?)",
            ("a.md", "b.md", time.time()),
        )
    assert is_own(db, ("a.md", "b.md"))


def test_a_new_note_where_one_was_moved_away_stays_in_the_index(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "first")
    move_note(vault, "a.md", "b.md")
    remove = indexer.remove_note

    def slow(index: IndexFile, path: str) -> None:
        write_note(vault, "a.md", "second")
        indexer.upsert_note(index, vault, path)
        remove(index, path)

    monkeypatch.setattr(indexer, "remove_note", slow)
    indexer.move_in_index(db, vault, ("a.md", "b.md"), [])
    assert {note.path for note in list_notes(db)} == {"a.md", "b.md"}
