from __future__ import annotations

import asyncio
import os
import random
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import httpx2 as httpx
import psycopg
import pytest

from cerebrum.accounts.vault_identity import reconcile_vaults
from cerebrum.history import recorder, versions, worker
from cerebrum.history.copy_file import FILE_NAME
from cerebrum.history.errors import HistoryError
from cerebrum.history.packing import pack_change, unpack_change
from cerebrum.history.recorder import change
from cerebrum.history.versions import VaultHistory
from cerebrum.notes.service import (
    delete_note,
    move_note,
    write_note,
)
from cerebrum.notes.trash import discard_note, restore_note
from cerebrum.settings import Settings
from tests.mcp_test_support import issue_test_access_token, mcp_test_client
from tests.postgres_support import attach_history, connect_accounts, connect_pool
from tests.test_mcp_tools import _call, _mcp_server

DAY = 86_400


def _run(statement: str) -> list[tuple[object, ...]]:
    with connect_pool().connection() as conn, conn.transaction():
        found = conn.execute(statement.encode())
        return [tuple(row.values()) for row in found] if found.description else []


def _rows(history: VaultHistory, columns: str) -> list[tuple[object, ...]]:
    return _run(
        f"SELECT {columns} FROM note_versions JOIN histories ON id = history"
        f" WHERE vault = '{history.vault}' ORDER BY n"
    )


def _log(history: VaultHistory) -> list[str]:
    """What was done to each note, the oldest first: who, through what, what."""
    columns = (
        "coalesce(account, '-') AS who, channel, action,"
        " convert_from(path, 'UTF8') AS path"
    )
    return [" ".join(map(str, row)) for row in _rows(history, columns)]


def _texts(history: VaultHistory, path: str) -> list[str]:
    """Every text of the note, the oldest first, without its frontmatter."""
    found = [history.text(v.n, v.path) for v in history.versions(path, None, 10_000)]
    return [
        text.decode().split("---\n")[-1].strip()
        for text in reversed(found)
        if text is not None
    ]


def test_each_save_is_a_version_of_whoever_made_it(
    vault: Path, history: VaultHistory
) -> None:
    with change(vault, "edit", "7", "web"):
        write_note(vault, "a.md", "one")
    with change(vault, "edit", "8", "mcp"):
        write_note(vault, "a.md", "two")
    with change(vault, "delete", "7", "api"):
        discard_note(vault, "a.md", retention_days=30)

    assert _log(history) == [
        "7 web create a.md",
        "8 mcp edit a.md",
        "7 api delete a.md",
    ]
    assert _texts(history, "a.md") == ["one", "two"]
    assert history.paths() == []


def test_a_delete_for_good_and_a_restore(vault: Path, history: VaultHistory) -> None:
    write_note(vault, "a.md", "one")
    trashed = discard_note(vault, "a.md", retention_days=30)
    assert trashed is not None
    with change(vault, "restore", "7", "web"):
        restore_note(vault, trashed)
    with change(vault, "delete", "7", "web"):
        delete_note(vault, "a.md")

    assert _log(history)[2:] == ["7 web restore a.md", "7 web delete a.md"]


def test_a_move_with_the_notes_it_relinks(vault: Path, history: VaultHistory) -> None:
    write_note(vault, "old.md", "[me](linker.md)")
    write_note(vault, "linker.md", "[x](old.md)")

    with change(vault, "move", "7", "web"):
        move_note(vault, "old.md", "sub/new.md", title="New")

    # One version for the move, though it wrote the note twice.
    assert _log(history)[2:] == [
        "7 web move old.md",
        "7 web move sub/new.md",
        "7 web relink linker.md",
    ]
    assert sorted(history.paths()) == ["linker.md", "sub/new.md"]
    assert _texts(history, "sub/new.md") == ["[me](linker.md)", "[me](../linker.md)"]
    assert _texts(history, "linker.md")[-1] == "[x](sub/new.md)"


def test_a_change_that_takes_back_what_it_did_is_told(history: VaultHistory) -> None:
    history.record(recorder.outside("edit"), [("a.md", b"one")])
    this = recorder.outside("edit")
    for text in (b"two", b"three", b"one"):
        history.record(this, [("a.md", text)])

    assert _texts(history, "a.md") == ["one", "three", "one"]


def test_a_version_from_another_program_is_kept_before_a_save_replaces_it(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "one")
    (vault / "a.md").write_text("typed elsewhere", encoding="utf-8")
    with change(vault, "edit", "7", "mcp"):
        write_note(vault, "a.md", "two")

    assert _log(history)[1:] == ["- outside edit a.md", "7 mcp edit a.md"]
    assert _texts(history, "a.md") == ["one", "typed elsewhere", "two"]


def test_the_scan_finds_what_other_programs_did(
    vault: Path, tmp_path: Path, history: VaultHistory
) -> None:
    scan = worker.Scan()
    (tmp_path / "private.md").write_text("no", encoding="utf-8")
    for name in ("a.md", "b.md", ".hidden/c.md", ".trash/d.md", 'odd "\\ è.md'):
        (vault / name).parent.mkdir(exist_ok=True)
        (vault / name).write_text(name, encoding="utf-8")
        os.utime(vault / name, (1, 1))
    (vault / "out.md").symlink_to(tmp_path / "private.md")
    (vault / "link.md").symlink_to(vault / "a.md")
    scan.run(history)
    assert set(history.paths()) == {"a.md", "b.md", 'odd "\\ è.md'}

    scan.run(history)
    assert len(_log(history)) == 3

    (vault / "a.md").write_text("new", encoding="utf-8")
    (vault / "b.md").unlink()
    scan.run(history)
    assert _log(history)[3:] == ["- outside edit a.md", "- outside delete b.md"]


def test_a_folder_or_a_link_in_the_place_of_a_note(
    vault: Path, history: VaultHistory
) -> None:
    for name in ("folder.md", "link.md", "real.md", "sub/in.md"):
        write_note(vault, name, name)
    for name in ("folder.md", "link.md"):
        (vault / name).unlink()
    (vault / "folder.md").mkdir()
    (vault / "link.md").symlink_to(vault / "real.md")
    (vault / "sub").rename(vault / "moved")
    (vault / "sub").symlink_to(vault / "moved")
    worker.Scan().run(history)

    assert sorted(history.paths()) == ["moved/in.md", "real.md"]


def _changed(kind: str, text: bytes, rng: random.Random) -> bytes:
    place = rng.randrange(len(text) + 1)
    if kind == "append":
        return b"stamp %d\n" % rng.randrange(10**9) + text[16:] + rng.randbytes(20)
    if kind == "insert":
        return text[:place] + rng.randbytes(30_000) + text[place:]
    if kind == "cut":
        return text[:place] + text[place + 9_000 :]
    return rng.randbytes(len(text) // 2)


@pytest.mark.parametrize("size", [0, 1, 500, 16 * 1024, 200_000])
def test_a_text_comes_back_from_its_difference(size: int) -> None:
    rng = random.Random(size)
    base = b" ".join(b"%d" % rng.randrange(10**6) for _ in range(size // 6))
    for kind in ("append", "insert", "cut", "other"):
        text = _changed(kind, base, rng)
        packed = pack_change(text, base)
        assert unpack_change(packed, base) == text
        if kind in ("append", "cut"):
            assert len(packed) < 300 + size // 100
        back = pack_change(text=base, base=text)
        assert unpack_change(back, text) == base


def test_many_versions_are_small_and_each_is_whole(history: VaultHistory) -> None:
    rng = random.Random(1)
    words = [b"word%d" % rng.randrange(10**6) for _ in range(8_000)]
    texts = []
    for number in range(130):
        words.append(b"added%d" % number)
        texts.append(b"at %d\n" % number + b" ".join(words))
        history.record(recorder.outside("edit"), [("a.md", texts[-1])])

    found = history.versions("a.md", None, 200)
    assert [history.text(v.n, "a.md") for v in reversed(found)] == texts
    size = sum(cast(int, row[0]) for row in _rows(history, "length(data)"))
    assert size < len(texts[0]) * 3


def test_versions_past_the_retention_are_gone(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(versions.time, "time", lambda: clock)
    clock = 1_700_000_000.0
    write_note(vault, "still.md", "never changed")
    for text in ("password", "clean", "newer"):
        clock += 10 * DAY
        write_note(vault, "a.md", text)

    # The version in force at the cutoff stays.
    assert history.forget_before(int(clock) - 5 * DAY)
    assert not history.forget_before(int(clock) - 5 * DAY)
    assert _texts(history, "a.md") == ["clean", "newer"]
    assert _texts(history, "still.md") == ["never changed"]

    write_note(vault, "a.md", "after")
    assert history.forget_before(int(clock) + DAY)
    assert _texts(history, "a.md") == ["after"]


def _live_through(history: VaultHistory, number: int, rng: random.Random) -> None:
    """One save, delete or move of one of three notes."""
    paths = ["a.md", "b.md", "c.md"]
    path, now = rng.choice(paths), history.paths()
    text = b"line\n" * 200 + b"%d" % number
    if number % 13 == 0 and path in now:
        history.record(recorder.outside("delete"), [(path, None)])
    elif number % 7 == 0 and path in now and len(now) < 3:
        new = next(p for p in paths if p not in now)
        moved = history.text(history.versions(path, None, 1)[0].n, path)
        history.record(recorder.outside("move"), [(path, None), (new, moved)])
    else:
        history.record(recorder.outside("edit"), [(path, text)])


def _every_text(history: VaultHistory) -> dict[int, bytes | None]:
    rows = _rows(history, "n, convert_from(path, 'UTF8') AS path, kind")
    return {
        cast(int, n): history.text(cast(int, n), str(path))
        for n, path, kind in rows
        if kind != "D"
    }


def test_dropping_old_versions_leaves_the_others_whole(
    history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(versions.time, "time", lambda: clock)
    monkeypatch.setattr(versions, "_AT_ONCE", 7)
    rng = random.Random(5)
    for number in range(300):
        clock = float(number)
        _live_through(history, number, rng)

    before = _every_text(history)
    assert None not in before.values()
    for cutoff in (40, 41, 150, 250):
        notes = sorted(history.paths())
        assert history.forget_before(cutoff)
        after = _every_text(history)
        assert after == {n: before[n] for n in after}
        assert sorted(history.paths()) == notes
        # What is left from before the cutoff is one version of a note at most.
        old = [at for (at,) in _rows(history, "at") if cast(int, at) <= cutoff]
        assert len(old) <= 3


def test_a_save_under_a_wrong_clock_drops_no_recent_version(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_700_000_000.0
    monkeypatch.setattr(versions.time, "time", lambda: clock)
    for clock in (now - 10 * DAY, now - 9 * DAY, 0.0, now):
        write_note(vault, "a.md", f"at {clock}")

    assert not history.forget_before(int(now) - 365 * DAY)
    assert len(_log(history)) == 4


def test_a_clean_up_that_stopped_is_finished_later(
    history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(10):
        text = b"same " * 50 + b"%d" % number
        history.record(recorder.outside("edit"), [("a.md", text)])
    monkeypatch.setattr(versions, "_AT_ONCE", 2)
    later = int(time.time()) + DAY
    # pylint: disable-next=protected-access
    real: Callable[..., None] = VaultHistory._stand_alone

    def stops(self: VaultHistory, db: object, n: int, dropped: object) -> None:
        if n == 5:
            raise psycopg.DataError("damaged")
        real(self, db, n, dropped)

    with monkeypatch.context() as patched:
        patched.setattr(VaultHistory, "_stand_alone", stops)
        with pytest.raises(HistoryError):
            history.forget_before(later)
    assert len(_texts(history, "a.md")) == 6

    assert history.forget_before(later)
    assert len(_texts(history, "a.md")) == 1


def test_a_damaged_version_harms_no_other(vault: Path, history: VaultHistory) -> None:
    write_note(vault, "b.md", "password")
    for number in range(3):
        write_note(vault, "a.md", "same " * 50 + str(number))
    _run("UPDATE note_versions SET data = '\\x00' WHERE n = 3")
    for number in range(3, 6):
        write_note(vault, "a.md", "same " * 50 + str(number))
    write_note(vault, "b.md", "clean")

    found = history.versions("a.md", None, 9)
    assert [v.n for v in found] == [7, 6, 5, 4, 3, 2]
    for version in found:
        if version.n in (3, 4):
            with pytest.raises(HistoryError):
                history.text(version.n, "a.md")
        else:
            assert history.text(version.n, "a.md") is not None

    # Nor does it keep old text from being dropped.
    _run("UPDATE note_versions SET at = 5 WHERE n <= 4")
    assert history.forget_before(5)
    assert [v.n for v in history.versions("a.md", None, 9)] == [7, 6, 5, 4]
    assert _texts(history, "b.md") == ["password", "clean"]
    assert history.forget_before(int(time.time()) + DAY)
    assert _texts(history, "b.md") == ["clean"]


def test_a_save_that_the_history_missed_is_found_by_the_scan(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "one")
    _run("ALTER TABLE note_versions ADD CONSTRAINT never CHECK (n < 2)")
    assert "two" in write_note(vault, "a.md", "two").content
    assert history.is_failing
    _run("ALTER TABLE note_versions DROP CONSTRAINT never")

    worker.Scan().run(history)
    assert not history.is_failing
    assert _texts(history, "a.md") == ["one", "two"]


def test_a_change_whose_save_failed_replaces_no_other_version(
    history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    this = recorder.outside("edit")
    with monkeypatch.context() as patched:
        # The first note is written, the second fails, so neither is kept.
        real, calls = versions.pack, [1]

        def pack(text: bytes) -> bytes:
            if not calls:
                raise MemoryError
            calls.pop()
            return real(text)

        patched.setattr(versions, "pack", pack)
        with pytest.raises(MemoryError):
            history.record(this, [("a.md", b"lost"), ("b.md", b"lost")])
    history.record(recorder.outside("edit"), [("a.md", b"theirs")])
    history.record(this, [("a.md", b"mine")])

    assert _texts(history, "a.md") == ["theirs", "mine"]


def test_a_reader_does_not_hold_up_a_save(history: VaultHistory) -> None:
    history.record(recorder.outside("edit"), [("a.md", b"one")])
    with history._reads() as db:  # pylint: disable=protected-access
        count = "SELECT count(*) AS count FROM note_versions"
        assert db.execute(count).fetchone() == {"count": 1}
        history.record(recorder.outside("edit"), [("a.md", b"two")])
        assert db.execute(count).fetchone() == {"count": 1}
    assert len(history.versions("a.md", None, 9)) == 2


def test_many_threads_at_once(vault: Path, history: VaultHistory) -> None:
    def save(who: int) -> None:
        for number in range(20):
            with change(vault, "edit", str(who), "api"):
                write_note(vault, f"{number % 2}.md", f"{who} {number}")

    threads = [threading.Thread(target=save, args=(who,)) for who in range(4)]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        history.forget_before(0)
        history.now()
    for thread in threads:
        thread.join()
    assert len(_log(history)) == 80
    assert not history.is_failing


def test_a_scan_ends_early_when_the_server_stops(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    for number in range(200):
        (vault / f"{number}.md").write_text("one")
    record = history.record
    begun = threading.Event()

    def slowly(*args: Any) -> Any:
        begun.set()
        time.sleep(0.05)
        return record(*args)

    monkeypatch.setattr(history, "record", slowly)

    async def stop_it() -> None:
        rounds = worker.Rounds()
        assert rounds.is_due(100, history)
        running = asyncio.create_task(worker._stoppable(rounds, 100, history))  # pylint: disable=protected-access
        await asyncio.to_thread(begun.wait, 10)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(stop_it())
    seen = len(history.paths())
    assert 0 < seen < 100
    # The thread has ended too.
    time.sleep(0.2)
    assert len(history.paths()) == seen


def test_a_round_that_fails_is_tried_again(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    rounds = worker.Rounds()
    (vault / "a.md").write_text("one")
    with monkeypatch.context() as patched:
        patched.setattr(VaultHistory, "forget_before", None)
        assert rounds.is_due(100, history)
        rounds.run(100, history, threading.Event())
    assert history.paths() == ["a.md"]
    assert not rounds.is_due(100 + worker.RETRY_SECONDS - 1, history)
    assert rounds.is_due(100 + worker.RETRY_SECONDS, history)

    rounds.run(200, history, threading.Event())
    assert not rounds.is_due(201, history)


def _old_file(folder: Path, script: str | None = None) -> Path:
    """The history that `tests/data/history_0_10.sql` makes."""
    folder.mkdir(exist_ok=True)
    file = folder / FILE_NAME
    with closing(sqlite3.connect(file)) as db:
        db.executescript(
            script or (Path(__file__).parent / "data/history_0_10.sql").read_text()
        )
    return file


def test_the_history_of_0_10_goes_on(vault: Path, tmp_path: Path) -> None:
    old = _old_file(tmp_path / "old")
    kept = old.read_bytes()
    attach_history(vault, old_file=old)
    history = recorder.history_of(vault)
    assert history is not None
    with closing(sqlite3.connect(old)) as db:
        columns = "n, path, at, account, channel, action, kind, other, hash, data"
        rows = db.execute(f"SELECT {columns} FROM versions ORDER BY n").fetchall()
        last = db.execute("SELECT max(n) FROM versions").fetchone()[0]
    assert _rows(history, columns) == rows
    assert [text[-5:] for text in _texts(history, "sub/b.md")] == [
        "e\ntwo",
        "e\ntwo",
        "three",
    ]
    # A cursor from before the update still works.
    cursor = (Path(__file__).parent / "data/history_0_10.sql").read_text()
    cursor = cursor.split("\n", maxsplit=1)[0].rsplit(" ", maxsplit=1)[1]
    (vault / "sub").mkdir()
    (vault / "sub/b.md").write_bytes(history.text(last - 1, "sub/b.md") or b"")
    worker.Scan().run(history)
    with change(vault, "edit", "3", "web"):
        write_note(vault, "sub/b.md", "four")
    found = history.after(cursor, 9)
    assert found is not None
    assert [(one.n, one.account) for one in found[0]] == [(last + 1, "3")]
    recorder.detach(vault)

    # Once: what the older version does later is not in it.
    attach_history(vault, old_file=old)
    assert len(_rows(history, "n")) == len(rows) + 1
    recorder.detach(vault)
    assert old.read_bytes() == kept


def test_an_old_file_that_was_never_used(vault: Path, tmp_path: Path) -> None:
    old = tmp_path / FILE_NAME
    old.touch()
    attach_history(vault, old_file=old)
    history = recorder.history_of(vault)
    assert history is not None and history.paths() == []
    recorder.detach(vault)


@pytest.mark.parametrize("content", [b"damaged" * 1000, None])
def test_without_a_history_the_notes_are_still_served(
    vault: Path, tmp_path: Path, content: bytes | None
) -> None:
    if content is None:
        old = _old_file(tmp_path, "PRAGMA user_version = 99")
    else:
        old = tmp_path / FILE_NAME
        old.write_bytes(content)
    kept = old.read_bytes()
    attach_history(vault, old_file=old)

    assert recorder.history_of(vault) is None
    assert recorder.has_failed(vault)
    assert write_note(vault, "a.md", "one").path == "a.md"
    recorder.detach(vault)
    # It may hold what can be saved, and the next start tries again.
    assert old.read_bytes() == kept
    assert _run("SELECT count(*) FROM histories") == [(0,)]


def test_a_copy_that_stops_leaves_nothing(vault: Path, tmp_path: Path) -> None:
    old = _old_file(tmp_path)
    with closing(sqlite3.connect(old)) as db:
        db.execute("UPDATE versions SET at = 'x' WHERE n = 4")
        db.commit()
    attach_history(vault, old_file=old)
    assert recorder.has_failed(vault)
    recorder.detach(vault)
    assert _run("SELECT count(*) FROM histories") == [(0,)]


def test_a_problem_that_passes_does_not_need_a_restart(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = connect_pool()
    with monkeypatch.context() as patched:

        def gone() -> None:
            raise psycopg.OperationalError("no answer")

        patched.setattr(pool, "connection", gone)
        recorder.attach(vault, "@main", pool)
        assert recorder.has_failed(vault)
    recorder.attach(vault, "@main", pool)
    assert recorder.has_failed(vault)

    later = time.monotonic() + recorder.RETRY_SECONDS
    monkeypatch.setattr(recorder.time, "monotonic", lambda: later)
    recorder.attach(vault, "@main", pool)
    assert recorder.history_of(vault) is not None
    assert not recorder.has_failed(vault)
    recorder.detach(vault)


def test_each_vault_has_its_own(vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    attach_history(vault)
    attach_history(other, "other")
    write_note(vault, "a.md", "one")
    write_note(other, "a.md", "theirs")
    write_note(other, "a.md", "theirs too")
    mine, theirs = recorder.history_of(vault), recorder.history_of(other)
    assert mine is not None and theirs is not None
    assert _texts(mine, "a.md") == ["one"]
    assert _texts(theirs, "a.md") == ["theirs", "theirs too"]
    assert mine.text(2, "a.md") is None
    assert theirs.after(mine.now(), 9) is None
    assert theirs.forget_before(int(time.time()) + DAY)
    assert _texts(mine, "a.md") == ["one"]
    recorder.detach(vault)
    recorder.detach(other)


def test_two_servers_number_the_versions_together(
    vault: Path, history: VaultHistory
) -> None:
    other = VaultHistory(vault, "@main", connect_pool())

    def save(which: VaultHistory, path: str) -> None:
        for number in range(30):
            which.record(recorder.outside("edit"), [(path, b"%d" % number)])

    threads = [
        threading.Thread(target=save, args=args)
        for args in ((history, "a.md"), (other, "b.md"), (other, "c.md"))
    ]
    cursor, seen = history.now(), 0
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads) or seen < 90:
        found = history.after(cursor, 7)
        assert found is not None
        page, cursor, _ = found
        assert [one.n for one in page] == list(range(seen + 1, seen + 1 + len(page)))
        seen += len(page)
    for thread in threads:
        thread.join()


def test_a_note_with_a_very_long_path_is_left_out(history: VaultHistory) -> None:
    long = "/".join([os.urandom(100).hex()] * 20) + ".md"
    history.record(recorder.outside("edit"), [(long, b"one"), ("a.md", b"two")])
    assert history.paths() == ["a.md"]


def _settings(vault: Path, **values: object) -> Settings:
    return Settings(
        auth_jwt_secret="x" * 32,
        auth_setup_token="y" * 32,
        cerebrum_vault_path=vault,
        **values,  # type: ignore[arg-type]
    )


def test_which_vaults_have_a_history(vault: Path, tmp_path: Path) -> None:
    vaults = [
        {"name": "same", "path": tmp_path / "same"},
        {"name": "other", "path": tmp_path / "other", "history": False},
        {
            "name": "read",
            "path": tmp_path / "read",
            "read_only": True,
            "index_path": tmp_path / "read.sqlite3",
        },
    ]
    on = _settings(vault, cerebrum_history=True, cerebrum_vaults=vaults)
    assert [c.history for c in on.vault_configs()] == [True, True, False, False]
    vaults[1]["history"] = True
    off = _settings(vault, cerebrum_history="", cerebrum_vaults=vaults)
    assert [c.history for c in off.vault_configs()] == [False, False, True, False]
    assert _settings(vault, cerebrum_history_retention_days=" ") == _settings(vault)


def _serve(vault: Path, port: int, log: Path) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_HISTORY": "true",
        "AUTH_JWT_SECRET": "x" * 32,
        "AUTH_SETUP_TOKEN": "y" * 32,
    }
    with log.open("ab") as out:
        server = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", "uvicorn", "cerebrum.main:app"]
            + ["--port", str(port)],
            env=env,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    for _ in range(300):
        try:
            httpx.get(f"http://127.0.0.1:{port}/api/health")
            return server
        except httpx.TransportError:
            time.sleep(0.1)
    server.kill()
    raise AssertionError(log.read_text())


def test_a_hard_kill_during_saves_loses_none_of_them(tmp_path: Path) -> None:
    connect_accounts()  # makes the database that the server is told of
    vault = tmp_path / "vault"
    vault.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}/api"
    saved = 0
    server = _serve(vault, port, tmp_path / "log")
    try:
        who = {"username": "ann", "password": "z" * 16}
        httpx.post(f"{base}/auth/register", json={**who, "token": "y" * 32})
        token = httpx.post(f"{base}/auth/login", json=who).json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}
        for _ in range(2):
            until = time.monotonic() + 2.5
            while time.monotonic() < until:
                answer = httpx.put(
                    f"{base}/notes/n.md", content=f"save {saved}.", headers=auth
                )
                assert answer.status_code == 200, answer.text
                saved += 1
            os.killpg(server.pid, signal.SIGKILL)
            server.wait()
            server = _serve(vault, port, tmp_path / "log")
    finally:
        os.killpg(server.pid, signal.SIGKILL)
        server.wait()

    attach_history(vault)
    history = recorder.history_of(vault)
    assert history is not None
    texts = _texts(history, "n.md")
    log = _log(history)
    recorder.detach(vault)
    assert saved > 20
    assert texts == [f"save {n}." for n in range(saved)]
    assert {line.split()[0] for line in log} == {"1"}


@pytest.mark.usefixtures("mcp_caller")
def test_every_route_and_tool_says_who_did_it(  # pylint: disable=too-many-locals
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    today = {"date": "2026-01-02"}
    with mcp_test_client(vault, monkeypatch) as client:
        history = recorder.history_of(vault)
        assert history is not None
        auth = {"Authorization": f"Bearer {issue_test_access_token(client)}"}

        def rest(method: str, path: str, **sent: object) -> dict[str, object]:
            answer = client.request(method, f"/api/{path}", headers=auth, **sent)
            assert answer.is_success, answer.text
            return cast(dict[str, object], answer.json()) if answer.content else {}

        def tool(name: str, **arguments: object) -> str:
            return str(_call(tools, name, arguments).content[0].text)

        rest("PUT", "notes/a.md", content="one")
        rest("PUT", "notes/a.md", content="two")
        rest("POST", "notes/a.md/move", json={"new_path": "b.md"})
        task = rest("POST", "tasks", json={"text": "water", **today})["task"]
        assert isinstance(task, dict)
        which = {key: task[key] for key in ("path", "line", "text")}
        rest("POST", "tasks/done", json={**which, "done": True, **today})
        rest("DELETE", "notes/b.md")
        trashed = rest("GET", "trash")["notes"]
        assert isinstance(trashed, list)
        rest("POST", "trash/restore", json={"path": trashed[0]["path"]})
        by_rest = len(_log(history))

        tools = _mcp_server(db)
        tool("create-note", path="c.md", content="one")
        tool("append-to-note", path="c.md", content="more")
        tool("edit-note", path="c.md", old_text="more", new_text="less")
        tool("update-note", path="c.md", content="two", base_version="*")
        tool("move-note", path="c.md", new_path="d.md")
        tool("add-task", text="feed", **today)
        tool("set-task-done", **which, done=False)
        gone = tool("delete-note", path="d.md").split("'")[3]
        tool("move-note", path=gone, new_path="d.md")

        log = _log(history)
    assert recorder.history_of(vault) is None
    daily = which["path"]
    assert log[:by_rest] == [
        "1 web create a.md",
        "1 web edit a.md",
        "1 web move a.md",
        "1 web move b.md",
        f"1 web task-add {daily}",
        f"1 web task-done {daily}",
        "1 web delete b.md",
        "1 web restore b.md",
    ]
    assert log[by_rest:] == [
        "1 mcp create c.md",
        "1 mcp edit c.md",
        "1 mcp edit c.md",
        "1 mcp edit c.md",
        "1 mcp move c.md",
        "1 mcp move d.md",
        f"1 mcp task-add {daily}",
        f"1 mcp task-undone {daily}",
        "1 mcp delete d.md",
        "1 mcp restore d.md",
    ]


def test_starting_the_accounts_over_keeps_the_history(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = Path(__file__).parents[2] / "website/docs/help/troubleshooting.md"
    commands = re.findall(r"-c '((?:TRUNCATE|INSERT)[^']+)'", page.read_text())
    assert len(commands) == 2
    monkeypatch.setenv("CEREBRUM_ACTIVITY_LOG", "true")
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    with mcp_test_client(vault, monkeypatch) as client:
        issue_test_access_token(client)
        write_note(vault, "a.md", "one")
    for command in commands:
        _run(command)
    assert _run("SELECT count(*) FROM users") == [(0,)]
    with mcp_test_client(vault, monkeypatch) as client:
        # The first account again, with the setup token.
        auth = {"Authorization": f"Bearer {issue_test_access_token(client)}"}
        assert client.get("/api/instance-settings", headers=auth).status_code == 200
        history = recorder.history_of(vault)
        assert history is not None
        assert _texts(history, "a.md") == ["one"]


def test_an_update_from_0_10_finds_its_history(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = vault / ".cerebrum" / "index.sqlite3-history"
    folder.parent.mkdir()
    _old_file(folder)
    with mcp_test_client(vault, monkeypatch) as client:
        issue_test_access_token(client)
    # Off: it stays where it is until it is turned on.
    assert _run("SELECT count(*) FROM histories") == [(0,)]
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    with mcp_test_client(vault, monkeypatch):
        history = recorder.history_of(vault)
        assert history is not None and history.vault == "@main"
        assert [one.action for one in history.versions("sub/b.md", None, 9)][-1] == (
            "edit"
        )


def test_a_history_belongs_to_the_vault_and_not_to_the_name(tmp_path: Path) -> None:
    accounts, pool = connect_accounts(), connect_pool()
    folders = [tmp_path / name for name in ("main", "hr", "team")]
    for folder in folders:
        folder.mkdir()
    main, hr, team = folders

    def start(name: str, work: Path | None) -> None:
        for folder in folders:
            recorder.detach(folder)
        vaults = [] if work is None else [{"name": "work", "path": work}]
        configs = _settings(
            main,
            cerebrum_vault_name=name,
            cerebrum_vaults=vaults,
            cerebrum_history=True,
        ).vault_configs()
        reconcile_vaults(accounts, configs)
        for config in configs:
            worker.start_history(config, pool)

    def paths(folder: Path) -> list[str]:
        history = recorder.history_of(folder)
        assert history is not None
        return history.paths()

    start("default", hr)
    write_note(main, "a.md", "one")
    write_note(hr, "salaries.md", "secret")
    start("personal", hr)
    assert (paths(main), paths(hr)) == (["a.md"], ["salaries.md"])

    # Out of the settings and back: the same vault. With another folder it isn't.
    start("personal", None)
    start("personal", hr)
    assert paths(hr) == ["salaries.md"]
    start("personal", None)
    start("personal", team)
    assert paths(team) == []
    assert _run("SELECT vault FROM histories WHERE vault LIKE 'work (%'")
    for folder in folders:
        recorder.detach(folder)


def test_a_copy_without_a_long_path_keeps_what_came_after(
    vault: Path, tmp_path: Path
) -> None:
    old = _old_file(tmp_path)
    with closing(sqlite3.connect(old)) as db:
        # The note was moved from there, and its new versions build on the old.
        db.execute(
            "UPDATE versions SET path = ? WHERE path = ?", (b"x" * 3000, b"a.md")
        )
        db.commit()
    attach_history(vault, old_file=old)
    history = recorder.history_of(vault)
    assert history is not None
    texts = _texts(history, "sub/b.md")
    recorder.detach(vault)
    assert [text[-5:] for text in texts] == ["e\ntwo", "three"]


def test_saves_do_not_queue_for_a_database_that_is_gone(
    history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def gone() -> None:
        asked.append(1)
        raise psycopg.OperationalError("no answer")

    now = time.monotonic()
    monkeypatch.setattr(versions.time, "monotonic", lambda: now)
    with monkeypatch.context() as patched:
        # pylint: disable-next=protected-access
        patched.setattr(history._pool, "connection", gone)
        for _ in range(3):
            with pytest.raises(HistoryError):
                history.record(recorder.outside("edit"), [("a.md", b"one")])
    assert len(asked) == 1
    now += 6
    history.record(recorder.outside("edit"), [("a.md", b"one")])
    assert not history.is_failing
