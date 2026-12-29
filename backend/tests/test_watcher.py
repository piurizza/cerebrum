from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest
from watchfiles import Change
from watchfiles._rust_notify import (  # pylint: disable=no-name-in-module
    WatchfilesRustInternalError,
)

from cerebrum.graph.service import get_backlinks
from cerebrum.index import indexer, watcher
from cerebrum.index.db import list_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import (
    PendingRenameCache,
    apply_watch_batch,
    hash_content,
    rebuild_index,
    upsert_note,
)
from cerebrum.index.watcher import VaultFilter, watch_vault
from cerebrum.notes.service import read_note, write_note
from cerebrum.settings import Settings
from tests.index_support import index_sql


def _settings(debounce_ms: int = 100) -> Settings:
    return Settings(
        auth_jwt_secret="x" * 32,
        auth_setup_token="y" * 32,
        watcher_debounce_ms=debounce_ms,
    )


async def _wait_until(check: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if check():
            return
        await asyncio.sleep(0.05)
    pytest.fail("condition not met before timeout")


async def _run_and_wait(
    conn: IndexFile,
    vault_root: Path,
    settings: Settings,
    mutate: Callable[[], None],
    check: Callable[[], bool],
) -> None:
    """Run `watch_vault` in the background, apply `mutate`, then poll
    `check` until it passes (or fail the test on timeout), stopping the
    watcher task cleanly either way."""
    stop_event = asyncio.Event()
    task = asyncio.create_task(watch_vault(conn, vault_root, settings, stop_event))
    try:
        await asyncio.sleep(0.2)  # let the OS-level watch attach before mutating
        mutate()
        await _wait_until(check)
    finally:
        stop_event.set()
        await task


def test_vault_filter_allows_only_markdown_outside_hidden_folders() -> None:
    vault_filter = VaultFilter(Path("/vault"))
    assert vault_filter(Change.added, "/vault/notes/a.md") is True
    assert vault_filter(Change.added, "/vault/notes/a.txt") is False
    assert vault_filter(Change.added, "/vault/.cerebrum/index.sqlite3") is False
    assert vault_filter(Change.added, "/vault/.cerebrum/decoy.md") is False
    assert vault_filter(Change.added, "/vault/.trash/y.md") is False
    assert vault_filter(Change.added, "/vault/.hidden.md") is False
    assert vault_filter(Change.added, "/elsewhere/a.md") is False


def test_vault_filter_rejects_notes_under_nested_hidden_folders() -> None:
    vault_filter = VaultFilter(Path("/vault"))
    assert vault_filter(Change.added, "/vault/a/.b/c.md") is False
    assert vault_filter(Change.added, "/vault/a/b/.c.md") is False
    assert vault_filter(Change.added, "/vault/a/b/c.md") is True


def test_vault_filter_accepts_a_vault_inside_a_hidden_folder() -> None:
    # Only the part of the path inside the vault counts.
    vault_filter = VaultFilter(Path("/home/me/.local/share/vault"))
    assert vault_filter(Change.added, "/home/me/.local/share/vault/a.md") is True
    assert vault_filter(Change.added, "/home/me/.local/share/vault/.git/a.md") is False


def test_creating_md_file_indexes_it(vault: Path, db: IndexFile) -> None:
    settings = _settings()

    def mutate() -> None:
        write_note(vault, "a.md", "---\ntitle: A\n---\nbody")

    def check() -> bool:
        return [note.path for note in list_notes(db)] == ["a.md"]

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))


def test_deleting_md_file_removes_index_row(vault: Path, db: IndexFile) -> None:
    write_note(vault, "a.md", "content")
    upsert_note(db, vault, "a.md")
    settings = _settings()

    def mutate() -> None:
        (vault / "a.md").unlink()

    def check() -> bool:
        return list_notes(db) == []

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))


def test_non_md_and_hidden_folder_changes_are_ignored(
    vault: Path, db: IndexFile
) -> None:
    settings = _settings()

    async def run() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(watch_vault(db, vault, settings, stop_event))
        try:
            await asyncio.sleep(0.2)
            (vault / "notes.txt").write_text("not markdown", encoding="utf-8")
            (vault / ".cerebrum").mkdir(exist_ok=True)
            (vault / ".cerebrum" / "decoy.md").write_text("decoy", encoding="utf-8")
            (vault / ".git").mkdir()
            (vault / ".git" / "README.md").write_text("git", encoding="utf-8")
            (vault / ".trash").mkdir()
            (vault / ".trash" / "y.md").write_text("trashed", encoding="utf-8")
            # Give the watcher ample time (well past debounce+step) to have
            # processed -- and correctly ignored -- every change before we
            # assert nothing landed in the index.
            await asyncio.sleep(settings.watcher_debounce_ms / 1000 + 1.0)
            assert list_notes(db) == []
        finally:
            stop_event.set()
            await task

    asyncio.run(run())


def test_external_rename_removes_old_and_indexes_new(
    vault: Path, db: IndexFile
) -> None:
    write_note(vault, "old.md", "content")
    upsert_note(db, vault, "old.md")
    settings = _settings()

    def mutate() -> None:
        (vault / "old.md").unlink()
        write_note(vault, "new.md", "content")

    def check() -> bool:
        return {note.path for note in list_notes(db)} == {"new.md"}

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))


def test_external_rename_relinks_third_note(vault: Path, db: IndexFile) -> None:
    """End-to-end complement to `test_apply_watch_batch_relinks_third_note_on_rename`
    (test_indexer.py) -- proves the same rename-pairing + link-repointing
    behavior through the REAL `watch_vault`/`awatch` loop, not by calling
    `apply_watch_batch` directly.
    """
    write_note(vault, "target.md", "content")
    write_note(vault, "linker.md", "See [T](target.md).")
    upsert_note(db, vault, "target.md")
    upsert_note(db, vault, "linker.md")
    settings = _settings()

    def mutate() -> None:
        (vault / "target.md").rename(vault / "renamed.md")

    def check() -> bool:
        return {note.path for note in list_notes(db)} == {"renamed.md", "linker.md"}

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))

    linker = read_note(vault, "linker.md")
    assert "[T](renamed.md)" in linker.content
    assert [note.path for note in get_backlinks(db, "renamed.md")] == ["linker.md"]


def test_unrelated_delete_and_create_in_same_batch_stay_independent(
    vault: Path, db: IndexFile
) -> None:
    """A plain delete and a plain create with DIFFERENT content landing in
    the same debounce batch must not be mistaken for a rename -- both are
    applied as independent remove/upsert through the real watch loop.
    """
    write_note(vault, "gone.md", "content that is going away")
    upsert_note(db, vault, "gone.md")
    settings = _settings()

    def mutate() -> None:
        (vault / "gone.md").unlink()
        write_note(vault, "fresh.md", "totally different content")

    def check() -> bool:
        return {note.path for note in list_notes(db)} == {"fresh.md"}

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))


def test_awatch_file_not_found_error_is_caught(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_awatch(  # pylint: disable=unreachable
        *_args: object, **_kwargs: object
    ):
        raise FileNotFoundError("vault root missing")
        yield  # pragma: no cover -- unreachable, keeps this an async generator

    monkeypatch.setattr(watcher, "awatch", fake_awatch)
    settings = _settings()

    async def run() -> None:
        stop_event = asyncio.Event()
        # Must return normally (not raise) within a tight timeout.
        await asyncio.wait_for(
            watch_vault(db, vault, settings, stop_event), timeout=2.0
        )

    asyncio.run(run())


def test_a_name_that_is_not_utf_8_does_not_end_the_watching(
    vault: Path, db: IndexFile, caplog: pytest.LogCaptureFixture
) -> None:
    def odd() -> None:
        Path(os.fsdecode(os.fsencode(vault) + b"/od\xffd.md")).touch()

    async def run() -> None:
        stop_event = asyncio.Event()
        watching = asyncio.create_task(watch_vault(db, vault, _settings(), stop_event))
        await asyncio.sleep(0.3)
        odd()
        await _wait_until(lambda: "starts again in 1 s" in caplog.text)
        await asyncio.sleep(1.3)
        write_note(vault, "later.md", "content")
        await _wait_until(lambda: "later.md" in {n.path for n in list_notes(db)})
        # A rescan leaves the file alone: to read it would end the watching again.
        await asyncio.to_thread(rebuild_index, db, vault)
        write_note(vault, "last.md", "content")
        await _wait_until(lambda: "last.md" in {n.path for n in list_notes(db)})
        stop_event.set()
        await asyncio.wait_for(watching, timeout=2.0)

    asyncio.run(run())
    assert caplog.text.count("Unable to decode path") == 1


def test_a_folder_whose_name_is_not_utf_8_does_not_end_the_watching(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watcher, "_PAUSE_SECONDS", 0.05)
    Path(os.fsdecode(os.fsencode(vault) + b"/od\xffd")).mkdir()

    async def run() -> None:
        stop_event = asyncio.Event()
        watching = asyncio.create_task(watch_vault(db, vault, _settings(), stop_event))
        await asyncio.sleep(1)
        for name in ("one.md", "two.md"):
            write_note(vault, name, "content")
            await _wait_until(
                lambda n=name: n in {note.path for note in list_notes(db)}
            )  # type: ignore[misc]
        stop_event.set()
        await asyncio.wait_for(watching, timeout=2.0)

    asyncio.run(run())


def test_a_watcher_that_keeps_failing_waits_longer_each_time_and_stops_at_once(
    vault: Path,
    db: IndexFile,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fake_awatch(*_args: object, **_kwargs: object):
        raise WatchfilesRustInternalError("boom")
        yield  # pragma: no cover -- unreachable, keeps this an async generator

    monkeypatch.setattr(watcher, "awatch", fake_awatch)
    monkeypatch.setattr(watcher, "_PAUSE_SECONDS", 0.05)

    async def run() -> None:
        stop_event = asyncio.Event()
        watching = asyncio.create_task(watch_vault(db, vault, _settings(), stop_event))
        await asyncio.sleep(0.5)
        stop_event.set()
        await asyncio.wait_for(watching, timeout=0.5)

    asyncio.run(run())
    assert 3 <= caplog.text.count("boom") <= 4


def test_relative_vault_root_does_not_raise(
    tmp_path: Path,
    vault: Path,
    db: IndexFile,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: `watch_vault` must `.resolve()` `vault_root` itself.

    `awatch()` always yields absolute paths regardless of the watch root
    given to it. Passing a *non-resolved* relative root (as
    `cerebrum_vault_path`'s own default, `./vault`, would be) makes
    `Path.relative_to` raise `ValueError` on the very first event unless
    `watch_vault` resolves the root before comparing against it.
    """
    monkeypatch.chdir(tmp_path)
    relative_root = Path(os.path.relpath(vault, start=tmp_path))
    assert not relative_root.is_absolute()
    settings = _settings()

    def mutate() -> None:
        write_note(vault, "a.md", "content")

    def check() -> bool:
        return [note.path for note in list_notes(db)] == ["a.md"]

    asyncio.run(_run_and_wait(db, relative_root, settings, mutate, check))


def test_debounce_setting_is_forwarded_to_awatch(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    async def fake_awatch(  # pylint: disable=unreachable
        *_args: object, **kwargs: object
    ):
        captured.update(kwargs)
        return
        yield  # pragma: no cover -- unreachable, keeps this an async generator

    monkeypatch.setattr(watcher, "awatch", fake_awatch)
    settings = _settings(debounce_ms=1234)

    async def run() -> None:
        stop_event = asyncio.Event()
        await watch_vault(db, vault, settings, stop_event)

    asyncio.run(run())

    assert captured["debounce"] == 1234


def test_per_file_processing_error_does_not_kill_watcher(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a single file's transient processing error (e.g. an
    `upsert_note` race) must not end the whole `watch_vault` coroutine --
    only the file that errored is skipped; a later, unrelated change is
    still processed. Code review found the original implementation's
    outer `try/except` swallowed per-file errors and returned, silently
    downgrading live sync to the 300s backstop rescan for the rest of the
    process's life.
    """
    real_upsert_note = indexer.upsert_note
    calls: list[str] = []

    def flaky_upsert_note(conn: IndexFile, vault_root: Path, path: str) -> None:
        calls.append(path)
        if path == "a.md":
            raise FileNotFoundError("simulated delete-race")
        real_upsert_note(conn, vault_root, path)

    monkeypatch.setattr(indexer, "upsert_note", flaky_upsert_note)
    settings = _settings()

    async def run() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(watch_vault(db, vault, settings, stop_event))
        try:
            await asyncio.sleep(0.2)
            write_note(vault, "a.md", "content a")  # triggers the simulated error
            await _wait_until(lambda: "a.md" in calls)

            # The watcher must still be running (not returned/crashed) and
            # must still process a subsequent, unrelated change.
            assert not task.done()
            write_note(vault, "b.md", "content b")
            await _wait_until(
                lambda: {note.path for note in list_notes(db)} == {"b.md"}
            )
        finally:
            stop_event.set()
            await task

    asyncio.run(run())


def test_same_path_conflicting_events_resolved_by_file_existence(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: `awatch()` yields a `set`, not a chronologically ordered
    sequence -- a rapid delete-then-recreate of the same path within one
    debounce window can land both a `deleted` and an `added` entry for it
    in the same batch, in arbitrary iteration order. `watch_vault` must
    resolve the final action from the file's actual current existence,
    not from whichever entry happens to be applied last.
    """
    write_note(vault, "a.md", "content")
    abs_path = str((vault / "a.md").resolve())

    async def fake_awatch(*_args: object, **_kwargs: object):
        # The file exists on disk (written above) -- both a `deleted` and
        # an `added` entry appear for it in one batch, deliberately in the
        # "wrong" order (deleted last) to prove order isn't what decides
        # the outcome.
        yield {(Change.added, abs_path), (Change.deleted, abs_path)}

    monkeypatch.setattr(watcher, "awatch", fake_awatch)
    settings = _settings()

    async def run() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(watch_vault(db, vault, settings, stop_event))
        try:
            await _wait_until(lambda: [n.path for n in list_notes(db)] == ["a.md"])
        finally:
            stop_event.set()
            await task

    asyncio.run(run())


def test_burst_of_rapid_writes_dispatches_once(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several writes to the same file within the debounce window must
    collapse into a single dispatched index write -- proving
    `watcher_debounce_ms` is actually wired through to `awatch`, not just
    present in config."""
    calls: list[str] = []
    real_upsert_note = indexer.upsert_note

    def counting_upsert_note(conn: IndexFile, vault_root: Path, path: str) -> None:
        calls.append(path)
        real_upsert_note(conn, vault_root, path)

    monkeypatch.setattr(indexer, "upsert_note", counting_upsert_note)
    settings = _settings(debounce_ms=400)

    async def run() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(watch_vault(db, vault, settings, stop_event))
        try:
            await asyncio.sleep(0.2)
            # Fire the whole burst back-to-back, with no `await` between
            # writes, so the underlying OS events land solidly inside a
            # single quiet-period/debounce grouping window regardless of
            # scheduler jitter.
            for i in range(5):
                write_note(vault, "a.md", f"content {i}")
            # Wait comfortably past the debounce cap so the whole burst has
            # had a chance to flush as one grouped batch.
            await asyncio.sleep(settings.watcher_debounce_ms / 1000 + 1.0)
        finally:
            stop_event.set()
            await task

    asyncio.run(run())

    assert calls == ["a.md"]


def test_external_rename_in_read_only_vault_does_not_relink(
    vault: Path, db: IndexFile, tmp_path: Path
) -> None:
    """Read-only variant of `test_external_rename_relinks_third_note`,
    through the real watch loop: `watch_vault` builds its own rename cache
    from these settings."""
    write_note(vault, "target.md", "content")
    write_note(vault, "linker.md", "See [T](target.md).")
    linker_bytes = (vault / "linker.md").read_bytes()
    upsert_note(db, vault, "target.md")
    upsert_note(db, vault, "linker.md")
    settings = Settings(
        auth_jwt_secret="x" * 32,
        auth_setup_token="y" * 32,
        watcher_debounce_ms=100,
        cerebrum_vault_path=vault,
        cerebrum_vault_read_only=True,
        cerebrum_index_path=tmp_path / "state" / "index.sqlite3",
        cerebrum_auth_db_path=tmp_path / "state" / "auth.sqlite3",
    )

    def mutate() -> None:
        (vault / "target.md").rename(vault / "renamed.md")

    def check() -> bool:
        return {note.path for note in list_notes(db)} == {"renamed.md", "linker.md"}

    asyncio.run(_run_and_wait(db, vault, settings, mutate, check))

    assert (vault / "linker.md").read_bytes() == linker_bytes


def test_a_note_indexed_as_it_is_now_is_not_indexed_again(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = vault / "a.md"
    file.write_text("one\n", encoding="utf-8")
    upsert_note(db, vault, "a.md")
    indexed: list[str] = []

    def upsert(conn: IndexFile, vault_root: Path, path: str) -> None:
        indexed.append(path)
        upsert_note(conn, vault_root, path)

    monkeypatch.setattr(indexer, "upsert_note", upsert)
    cache = PendingRenameCache(window_seconds=30)
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert not indexed

    # Another text with the time of the old one, as a coarse clock gives.
    before = file.stat()
    file.write_text("two\n", encoding="utf-8")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert indexed == ["a.md"]

    # The same text saved again: the time in the index follows.
    os.utime(file, (1, 1))
    apply_watch_batch(db, vault, {"a.md"}, cache)
    assert indexed == ["a.md", "a.md"]


def test_an_indexed_note_that_now_leads_out_of_the_vault_stops_no_batch(
    vault: Path, tmp_path: Path, db: IndexFile
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("secret\n", encoding="utf-8")
    for name in ("a.md", "b.md"):
        (vault / name).write_text("one\n", encoding="utf-8")
        upsert_note(db, vault, name)
    (vault / "a.md").unlink()
    (vault / "a.md").symlink_to(outside)
    (vault / "b.md").write_text("changed\n", encoding="utf-8")

    apply_watch_batch(db, vault, {"a.md", "b.md"}, PendingRenameCache(30))

    bodies = [row[0] for row in index_sql(db, "SELECT body FROM notes_fts")]
    assert "changed" in bodies
    assert not any("secret" in body for body in bodies)


def test_a_row_that_is_still_being_written_does_not_count_as_indexed(
    vault: Path, db: IndexFile
) -> None:
    file = vault / "a.md"
    file.write_text("one\n", encoding="utf-8")
    upsert_note(db, vault, "a.md")
    file.write_text("two\n", encoding="utf-8")
    row = (hash_content("two\n"), file.stat().st_mtime)
    batch = threading.Thread(
        target=apply_watch_batch, args=(db, vault, {"a.md"}, PendingRenameCache(30))
    )

    with suppress(RuntimeError), db.writing() as conn:
        conn.execute("UPDATE notes SET content_hash = ?, mtime = ?", row)
        batch.start()
        batch.join(0.2)
        assert batch.is_alive()
        raise RuntimeError  # undoes the update

    batch.join(5)
    assert index_sql(db, "SELECT body FROM notes_fts").fetchall()[0][0] == "two"
