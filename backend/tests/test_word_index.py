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
_SOUNDS = [f"{one}{two}" for one in "bdfgklmnprstvz" for two in "aeiou"]
# As in real notes, a few words are in many notes and most in a few: only then does
# it show in the scores how rare a word is.
_RARE = [
    "".join(random.Random(number).choices(_SOUNDS, k=2 + number % 4))
    for number in range(2_000)
]
_HOW_OFTEN = [1 / (rank + 3) for rank in range(len(_RARE))]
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
    "_ cat",
    *(
        " ".join(random.Random(number).choices(_RARE[:: 1 + number % 9], k=k))
        for number in range(12)
        for k in (1, 3, 8)
    ),
]


def _body(chance: random.Random, words: int) -> str:
    return " ".join(
        chance.choices(_RARE, _HOW_OFTEN, k=words)
        + chance.choices(_WORDS, k=chance.randint(0, 4))
    )


@pytest.fixture(autouse=True)
def every_vault_is_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(word_index, "FEWEST_NOTES", 1)


@pytest.fixture
def index(vault: Path, tmp_path: Path) -> Iterator[IndexFile]:
    chance = random.Random(1)
    for number in range(400):
        _write(vault, number, _body(chance, chance.randint(1, 60)))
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
            (hit.path, f"{hit.score:.12e}")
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
    assert _is_as_sqlite(index, monkeypatch) > 150
    assert _is_as_sqlite(index, monkeypatch, NoteScope(folder="work")) > 150
    assert _is_as_sqlite(index, monkeypatch, NoteScope(folder="nowhere")) >= 0


def test_a_search_sees_what_was_just_saved(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = index_sql(index, "SELECT generation FROM word_index").fetchone()[0]
    for number, body in ((5, "cat " * 30), (6, "kubernetes"), (900, "deploy room 3")):
        upsert_note(index, vault, _write(vault, number, body))
    remove_note(index, search(index, "cat", 3)[2].path)
    assert search(index, "cat", 1)[0].path == "work/n5.md"
    assert _is_as_sqlite(index, monkeypatch) > 150
    # And read again: saved twice before it was taken over.
    upsert_note(index, vault, _write(vault, 5, "über"))
    assert search(index, "cat", 1)[0].path != "work/n5.md"
    assert index_sql(index, "SELECT generation FROM word_index").fetchone()[0] == before
    _update(index)
    assert not index_sql(index, "SELECT * FROM word_changes")
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_after_many_changes_sqlite_answers_until_they_are_taken_over(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(60):
        upsert_note(index, vault, _write(vault, number, f"cat {number}"))
    assert _is_as_sqlite(index, monkeypatch) == 0
    _update(index)
    assert _is_as_sqlite(index, monkeypatch) > 150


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
        assert _is_as_sqlite(other, monkeypatch) > 150
        upsert_note(index, vault, _write(vault, 5, "kubernetes " * 9))
        _update(index)
        assert search(other, "kubernetes", 1)[0].path == "work/n5.md"
        assert _is_as_sqlite(other, monkeypatch) > 150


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
    assert _is_as_sqlite(index, monkeypatch) > 150
    _update(index)
    assert not index_sql(index, "SELECT * FROM word_changes")
    assert _is_as_sqlite(index, monkeypatch) > 150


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


@pytest.mark.parametrize(
    "damage", ["gone", "emptied", "no files", "*.store", "*.idx", "*.term", "*.fast"]
)
def test_a_damaged_folder_is_made_again(
    tmp_path: Path,
    index: IndexFile,
    damage: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [folder] = _words(index).folder.iterdir()
    index.close()
    if damage == "gone":
        shutil.rmtree(folder)
    for file in folder.glob(damage if "*" in damage else "*"):
        if damage == "emptied":
            file.write_bytes(b"")
        elif damage == "no files":
            file.unlink()
        else:
            data = file.read_bytes()
            file.write_bytes(bytes(len(data) // 2) + data[len(data) // 2 :])
    with closing(connect(tmp_path / "index.sqlite3")) as again:
        # Some may be answered before the damage is read.
        assert _is_as_sqlite(again, monkeypatch) < 10
        _words(again)._rest_until = 0  # pylint: disable=protected-access
        # On its own: nothing has to be saved for it.
        _update(again)
        assert _is_as_sqlite(again, monkeypatch) > 150
        assert [other.name for other in _words(again).folder.iterdir()] != [folder.name]


@pytest.mark.parametrize("change", ["deleted", "filled in"])
def test_what_tantivy_still_counts_of_old_notes_changes_nothing(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Many short notes that are gone make its average length far too short."""
    chance = random.Random(2)
    stubs = [_write(vault, number, "cat") for number in range(1000, 1800)]
    for path in stubs:
        upsert_note(index, vault, path)
    _update(index)
    for number, path in enumerate(stubs[:500]):
        if change == "deleted":
            remove_note(index, path)
        else:
            _write(vault, 1000 + number, _body(chance, chance.randint(50, 400)))
            upsert_note(index, vault, path)
    _update(index)
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_a_very_long_note_that_waits_changes_nothing(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upsert_note(index, vault, _write(vault, 5, _body(random.Random(3), 60_000)))
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_a_folder_is_made_again_when_notes_became_much_shorter(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What it knows of notes with long words holds for the average they had."""
    [folder] = _words(index).folder.iterdir()
    for number in range(400):
        upsert_note(index, vault, _write(vault, number, "cat" if number else "dog"))
    _update(index)
    assert folder not in list(_words(index).folder.iterdir())
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_a_search_that_began_earlier_does_not_go_back_to_an_older_folder(
    index: IndexFile, vault: Path
) -> None:
    [state] = index_sql(index, "SELECT * FROM word_index")
    name, before = state["name"], state["generation"]
    upsert_note(index, vault, _write(vault, 5, "kubernetes"))
    _update(index)
    words = _words(index)
    newest = words._open(name, before + 1)  # pylint: disable=protected-access
    assert words._open(name, before) is newest  # pylint: disable=protected-access


def test_an_index_that_was_deleted_leaves_no_folder(
    index: IndexFile, vault: Path, tmp_path: Path
) -> None:
    """By another process, which removed the vault."""
    upsert_note(index, vault, _write(vault, 5, "kubernetes"))
    (tmp_path / "index.sqlite3").unlink()
    shutil.rmtree(_words(index).folder)
    assert not _words(index).update(index)
    assert not _words(index).folder.exists()


def test_phrases_ids_and_long_words_are_left_to_sqlite(
    index: IndexFile, vault: Path
) -> None:
    long = "x" * 40
    upsert_note(index, vault, _write(vault, 5, f"the red door ABC-123 {long}y"))
    _update(index)
    for query in ('"red door"', "ABC-123", long):
        assert [hit.path for hit in search(index, query, 5)][0] == "work/n5.md"


def test_a_small_vault_and_one_in_memory_have_none(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(word_index, "FEWEST_NOTES", 3)
    for number in range(2):
        _write(vault, number, "cat")
    with closing(connect(tmp_path / "index.sqlite3")) as small:
        assert not _words(small).update(small)
        assert not caplog.text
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
            assert _is_as_sqlite(index, monkeypatch) > 150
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
        rare = _RARE[number % 40]
        body = ["", rare, f"{rare} " * 9 + "x " * number][number % 3]
        title = f"characteristically {rare}" if number % 2 else rare
        (vault / f"n{number}.md").write_text(
            f"---\ntitle: {title}\n---\n{body}\n", encoding="utf-8"
        )
    with closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        _update(index)
        assert _is_as_sqlite(index, monkeypatch) > 150


def test_a_short_note_with_a_very_long_word_still_comes_first(
    vault: Path, tmp_path: Path
) -> None:
    """Tantivy counts it as longer than all the others with the word."""
    for number in range(200):
        # A word in the title counts as five.
        body = ("meeting " if number < 60 else "about ") * 5 + "more " * (number % 30)
        (vault / f"n{number}.md").write_text(f"{body}\n", encoding="utf-8")
    title = f"meeting {'long' * 8} {'very' * 8} {'many' * 8}"
    (vault / "first.md").write_text(f"---\ntitle: {title}\n---\n", encoding="utf-8")
    with closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        _update(index)
        assert [hit.path for hit in search(index, "meeting", 1)] == ["first.md"]


@pytest.mark.parametrize("often", [1, 50])
def test_notes_with_long_titles_do_not_slow_the_others_down(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch, often: int
) -> None:
    """They are searched for on their own, and still found."""
    for number in range(often):
        words = " ".join([_RARE[number], *_WORDS[:9]] * 4)
        text = f"---\ntitle: {words} {'long' * 7}\n---\n"
        (vault / f"titled{number}.md").write_text(text, encoding="utf-8")
        upsert_note(index, vault, f"titled{number}.md")
    _update(index)
    assert index_sql(index, "SELECT slack FROM word_index").fetchone()[0] > 1.1
    scored = 0
    searches = word_index._Search  # pylint: disable=protected-access
    note_at = searches._note_at  # pylint: disable=protected-access

    def counted(*args: Any) -> Any:
        nonlocal scored
        scored += 1
        return note_at(*args)

    monkeypatch.setattr(searches, "_note_at", counted)
    search(index, f"{_RARE[0]} {_RARE[1]} {_RARE[2]}", 10)
    assert 10 <= scored < 60 + often
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_many_long_titles_are_ranked_as_sqlite_does(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when more are asked for than one search for them all brings."""
    chance = random.Random(5)
    for number in range(900):
        title = _body(chance, chance.randint(1, 40)) if number % 3 == 0 else "x"
        body = _body(chance, chance.choice([0, 3, 30, 200]))
        text = f"---\ntitle: {title}\ntags: [t{number % 4}]\n---\n{body}\n"
        (vault / f"n{number}.md").write_text(text, encoding="utf-8")
    queries = [
        prefix + " ".join(chance.choices(_RARE[:300], _HOW_OFTEN[:300], k=k))
        for prefix in ("", "#t1 ", "-#t1 ")
        for k in (1, 2, 5)
        for _ in range(25)
    ]
    with closing(connect(tmp_path / "index.sqlite3")) as index:
        rebuild_index(index, vault)
        _update(index)
        assert index_sql(index, "SELECT slack FROM word_index").fetchone()[0] > 1.1

        def answers() -> Any:
            return [
                [(hit.path, hit.score) for hit in search(index, query, limit)]
                for query in queries
                for limit in (10, 50, 200)
            ]

        fast = answers()
        monkeypatch.setattr(index, "words", None)
        assert fast == answers()


def test_a_search_that_would_score_too_many_is_left_to_sqlite(
    index: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(word_index, "_LEAST_SPENT", 200)
    assert 20 < _is_as_sqlite(index, monkeypatch) < 300


def test_a_folder_that_counts_too_many_deleted_notes_is_made_again(
    index: IndexFile, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(word_index, "_MOST_BEHIND", 1.1)
    stubs = [_write(vault, number, "cat") for number in range(1000, 1900)]
    for path in stubs:
        upsert_note(index, vault, path)
    _update(index)
    [folder] = _words(index).folder.iterdir()
    for path in stubs:
        remove_note(index, path)
    _update(index)
    assert folder.is_dir()
    assert _is_as_sqlite(index, monkeypatch) > 150
    _update(index)
    assert not folder.exists()
    assert _is_as_sqlite(index, monkeypatch) > 150


def test_a_vault_without_notes_has_no_folder(
    index: IndexFile, vault: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with index.reading() as conn:
        paths = [row["path"] for row in conn.execute("SELECT path FROM notes")]
    for path in paths:
        remove_note(index, path)
    _update(index)
    assert not search(index, "cat", 5)
    assert not _words(index).folder.exists()
    upsert_note(index, vault, _write(vault, 5, "cat"))
    _update(index)
    assert search(index, "cat", 5)
    assert not caplog.text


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
