"""The word index of a large vault answers as SQLite does, whatever happens to it."""

from __future__ import annotations

import multiprocessing
import os
import random
import shutil
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.index import word_index
from cerebrum.index.db import connect, connect_in_memory, paths_with_every_word
from cerebrum.index.db import search_notes as search
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import rebuild_index, remove_note, upsert_note
from cerebrum.index.scope import EVERY_NOTE, NoteScope
from cerebrum.index.word_index import WordIndex
from cerebrum.index.word_worker import THREAD_NAME, WordWorker
from tests.index_support import index_sql

# `admin` and `vaults_dir` are fixtures.
from tests.test_runtime_vaults import (  # noqa: F401  # pylint: disable=unused-import
    _create_ready,
    _search,
    _write_note,
    admin,
    vaults_dir,
)

_WORDS = [
    "deploy",
    "deployment",
    "deploying",
    "server",
    "servers",
    "room",
    "3",
    "30",
    "café",
    "cafés",
    "über",
    "category",
    "cat",
    "cats",
    "note",
    "notes",
    "the",
    "a",
    "in",
    "of",
    "plan",
    "planning",
    "x7",
    "kubernetes",
    "会議",
    "naïve",
    "run",
    "running",
    "runner",
    "policy",
    "policies",
    "boy",
    "boys",
]
_QUERIES = [
    "deploy",
    "the",
    "a",
    "cat",
    "room 3",
    "café",
    "会議",
    "über plan",
    "serv ca",
    "the note of the deployment in a room",
    "planning policies boys running",
    "policies policies",
    "status:open cat",
    "-status:open server",
    "#team cat",
    "#team status:open run note",
    "nothing",
    "nothing cat",
]


@pytest.fixture(autouse=True)
def every_vault_is_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(word_index, "FEWEST_NOTES", 1)


@pytest.fixture
def index(vault: Path, tmp_path: Path) -> Iterator[IndexFile]:
    chance = random.Random(1)
    for number in range(400):
        _write(vault, number, " ".join(chance.choices(_WORDS, k=chance.randint(1, 60))))
    with closing(connect(tmp_path / "index.sqlite3")) as opened:
        rebuild_index(opened, vault)
        _update(opened)
        yield opened


def _write(vault: Path, number: int, body: str) -> str:
    path = f"{'work' if number % 3 else 'home'}/n{number}.md"
    replaced = "superseded_by: other\n" if number % 11 == 0 else ""
    text = (
        f"---\nstatus: {'open' if number % 2 else 'done'}\n{replaced}"
        f"tags: [{'team' if number % 4 else 'mine'}]\n---\n"
        f"# {body.split()[0] if body else 'x'} {number}\n\n{body}\n"
    )
    (vault / path).parent.mkdir(exist_ok=True)
    (vault / path).write_text(text, encoding="utf-8")
    os.utime(vault / path, (1_700_000_000 + number % 7, 1_700_000_000 + number % 7))
    return path


def _words(index: IndexFile) -> WordIndex:
    assert index.words is not None
    return index.words


def _update(index: IndexFile) -> None:
    while _words(index).update(index):
        pass


def _answers(index: IndexFile, query: str, scope: NoteScope) -> Any:
    return [
        [
            (hit.path, round(hit.score or 0, 9))
            for hit in search(index, query, limit, match_all=match_all, scope=scope)
        ]
        for limit in (1, 10, 40)
        for match_all in (False, True)
    ]


def _is_as_sqlite(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch, scope: NoteScope = EVERY_NOTE
) -> int:
    """Asserts it for every query, and returns how often the word index answered."""
    answered = 0
    ranked = WordIndex.ranked

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal answered
        rows = ranked(*args, **kwargs)
        answered += rows is not None
        return rows

    with monkeypatch.context() as patched:
        patched.setattr(WordIndex, "ranked", counted)
        fast = [_answers(index, query, scope) for query in _QUERIES]
        paths = [hit.path for hit in search(index, "cat run the", 10)]
        every = paths_with_every_word(index, "cat run", paths)
        patched.setattr(index, "words", None)
        assert fast == [_answers(index, query, scope) for query in _QUERIES]
        assert every == paths_with_every_word(index, "cat run", paths)
    return answered


def test_a_search_answers_as_sqlite_does(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _is_as_sqlite(index, monkeypatch) > 80
    assert _is_as_sqlite(index, monkeypatch, NoteScope(folder="work")) > 50
    assert _is_as_sqlite(index, monkeypatch, NoteScope(folder="nowhere")) >= 0


def test_a_search_sees_what_was_just_saved(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = index_sql(index, "SELECT generation FROM word_index").fetchone()[0]
    for number, body in ((5, "cat " * 30), (6, "kubernetes"), (900, "deploy room 3")):
        upsert_note(index, vault, _write(vault, number, body))
    remove_note(index, search(index, "cat", 3)[2].path)
    assert search(index, "cat", 1)[0].path == "work/n5.md"
    assert _is_as_sqlite(index, monkeypatch) > 80
    # And read again: saved twice before it was taken over.
    upsert_note(index, vault, _write(vault, 5, "über"))
    assert search(index, "cat", 1)[0].path != "work/n5.md"
    assert index_sql(index, "SELECT generation FROM word_index").fetchone()[0] == before
    _update(index)
    assert not index_sql(index, "SELECT * FROM word_changes")
    assert _is_as_sqlite(index, monkeypatch) > 80


def test_after_many_changes_sqlite_answers_until_they_are_taken_over(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(60):
        upsert_note(index, vault, _write(vault, number, f"cat {number}"))
    assert _is_as_sqlite(index, monkeypatch) == 0
    _update(index)
    assert _is_as_sqlite(index, monkeypatch) > 80


def test_a_change_during_the_update_is_not_lost(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upsert_note(index, vault, _write(vault, 5, "first"))
    entries = word_index._entries  # pylint: disable=protected-access

    def saved_meanwhile(note: Any) -> str:
        monkeypatch.setattr(word_index, "_entries", entries)
        upsert_note(index, vault, _write(vault, 5, "second"))
        return entries(note)

    monkeypatch.setattr(word_index, "_entries", saved_meanwhile)
    assert _words(index).update(index)
    assert [hit.path for hit in search(index, "second", 5)] == ["work/n5.md"]
    assert not search(index, "first", 5)
    _update(index)
    assert [hit.path for hit in search(index, "second", 5)] == ["work/n5.md"]
    assert not search(index, "first", 5)


def test_another_process_sees_the_update(
    index: IndexFile, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(connect(tmp_path / "index.sqlite3")) as other:
        assert _is_as_sqlite(other, monkeypatch) > 80
        upsert_note(index, vault, _write(vault, 5, "kubernetes " * 9))
        _update(index)
        assert search(other, "kubernetes", 1)[0].path == "work/n5.md"
        assert _is_as_sqlite(other, monkeypatch) > 80


def _die_after_writing(file: Path) -> None:
    index = connect(file)

    # Tantivy has the note, and SQLite still says it waits.
    def die() -> Any:
        os._exit(1)

    setattr(index, "writing", die)  # noqa: B010 -- a type checker's view of it stays
    _words(index).update(index)


def test_a_process_that_dies_during_the_update_blocks_nobody(
    index: IndexFile, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upsert_note(index, vault, _write(vault, 5, "kubernetes " * 9))
    dying = multiprocessing.get_context("spawn").Process(
        target=_die_after_writing, args=(tmp_path / "index.sqlite3",)
    )
    dying.start()
    dying.join(30)
    assert dying.exitcode == 1
    assert _is_as_sqlite(index, monkeypatch) > 80
    _update(index)
    assert not index_sql(index, "SELECT * FROM word_changes")
    assert _is_as_sqlite(index, monkeypatch) > 80


def test_one_process_updates_at_a_time(index: IndexFile, vault: Path) -> None:
    upsert_note(index, vault, _write(vault, 5, "kubernetes"))
    [folder] = _words(index).folder.iterdir()
    other = word_index.tantivy.Index(
        word_index._SCHEMA,  # pylint: disable=protected-access
        path=str(folder),
    ).writer(15_000_000, 1)
    # Still waiting, and to be looked at again.
    assert _words(index).update(index)
    assert len(index_sql(index, "SELECT * FROM word_changes")) == 1
    other.wait_merging_threads()
    _update(index)
    assert not index_sql(index, "SELECT * FROM word_changes")


@pytest.mark.parametrize("damage", ["gone", "emptied", "one file gone"])
def test_a_damaged_folder_is_made_again(
    vault: Path,
    tmp_path: Path,
    index: IndexFile,
    damage: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [folder] = _words(index).folder.iterdir()
    index.close()
    if damage == "gone":
        shutil.rmtree(folder)
    else:
        for file in folder.glob("*.store" if damage == "one file gone" else "*"):
            if damage == "emptied":
                file.write_bytes(b"")
            else:
                file.unlink()
    with closing(connect(tmp_path / "index.sqlite3")) as again:
        assert _is_as_sqlite(again, monkeypatch) == 0
        monkeypatch.setattr(word_index, "_REST_SECONDS", 0)
        _words(again)._rest_until = 0  # pylint: disable=protected-access
        upsert_note(again, vault, _write(vault, 5, "kubernetes"))
        _update(again)
        _update(again)
        assert _is_as_sqlite(again, monkeypatch) > 80
        assert len(list(_words(again).folder.iterdir())) == 1


def test_phrases_ids_and_long_words_are_left_to_sqlite(
    index: IndexFile, vault: Path
) -> None:
    long = "x" * 40
    upsert_note(index, vault, _write(vault, 5, f"the red door ABC-123 {long}y"))
    _update(index)
    for query in ('"red door"', "ABC-123", long):
        assert [hit.path for hit in search(index, query, 5)][0] == "work/n5.md"


def test_a_small_vault_and_one_in_memory_have_none(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(word_index, "FEWEST_NOTES", 3)
    for number in range(2):
        _write(vault, number, "cat")
    with closing(connect(tmp_path / "index.sqlite3")) as small:
        rebuild_index(small, vault)
        assert not _words(small).update(small)
        assert not _words(small).folder.exists()
        assert not index_sql(small, "SELECT * FROM word_changes")
        assert len(search(small, "cat", 5)) == 2
    with closing(connect_in_memory()) as memory:
        assert memory.words is None


def test_an_error_of_sqlite_is_not_hidden(index: IndexFile) -> None:
    index_sql(index, "ALTER TABLE word_changes RENAME TO gone")
    with pytest.raises(sqlite3.OperationalError):
        search(index, "cat", 5)


def _wait_until_nothing_waits(index: IndexFile) -> None:
    until = time.monotonic() + 20
    while time.monotonic() < until:
        state = index_sql(index, "SELECT ready FROM word_index").fetchone()
        waits = index_sql(index, "SELECT * FROM word_changes")
        if state and state["ready"] and not waits:
            return
        time.sleep(0.05)
    pytest.fail("the word index was not brought up to date")


def test_the_worker_brings_an_index_up_to_date_after_each_save(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(30):
        _write(vault, number, f"cat {number}")
    worker = WordWorker()
    with closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        worker.start()
        try:
            worker.add(index)
            _wait_until_nothing_waits(index)
            upsert_note(index, vault, _write(vault, 5, "kubernetes"))
            _wait_until_nothing_waits(index)
            assert _is_as_sqlite(index, monkeypatch) > 50
            worker.remove(index)
            upsert_note(index, vault, _write(vault, 6, "kubernetes"))
            time.sleep(0.5)
            assert len(index_sql(index, "SELECT * FROM word_changes")) == 1
        finally:
            worker.stop()
    assert not [t for t in threading.enumerate() if t.name == THREAD_NAME]


def test_the_worker_outlives_an_index_it_cannot_update(
    vault: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write(vault, 1, "cat")
    broken = connect(tmp_path / "broken.sqlite3")
    index_sql(broken, "DROP TABLE word_changes")
    worker = WordWorker()
    with closing(broken), closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        worker.start()
        try:
            worker.add(broken)
            worker.add(index)
            _wait_until_nothing_waits(index)
        finally:
            worker.stop()
    assert "could not update" in caplog.text


def test_a_note_changed_twice_is_not_read_from_the_first_time(
    index: IndexFile, vault: Path
) -> None:
    """The numbers in `word_changes` begin again after an update."""
    upsert_note(index, vault, _write(vault, 5, "first"))
    assert search(index, "first", 5)
    _update(index)
    upsert_note(index, vault, _write(vault, 5, "second"))
    assert not search(index, "first", 5)
    assert search(index, "second", 5)


def test_notes_with_only_a_long_title_and_ties_are_ranked_as_sqlite_does(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tantivy counts the first as longer than they are, and rounds the others."""
    for number in range(300):
        body = ["", "cat", "cat " * 40 + "x " * number][number % 3]
        title = "characteristically cat" if number % 2 else "cat"
        (vault / f"n{number}.md").write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
    with closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        _update(index)
        assert _is_as_sqlite(index, monkeypatch) > 50


def test_removing_a_vault_removes_its_word_index(
    admin: TestClient,  # noqa: F811
    vaults_dir: Path,  # noqa: F811
) -> None:
    _write_note(vaults_dir / "support", "guide.md")
    _create_ready(admin, "support")
    state = vaults_dir / "support" / ".cerebrum"
    words = state / "index.sqlite3-words"
    until = time.monotonic() + 10
    while not list(words.glob("*/meta.json")) and time.monotonic() < until:
        time.sleep(0.05)
    assert list(words.glob("*/meta.json"))
    assert _search(admin, "support", "supportword") == ["guide.md"]

    assert admin.delete("/api/vaults/support").status_code == 204

    assert not words.exists()
    assert not (state / "index.sqlite3").exists()
    assert (vaults_dir / "support" / "guide.md").is_file()
