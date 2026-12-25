"""The archive of `python -m cerebrum.backup`."""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import subprocess
import tarfile
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

import pytest

from cerebrum import auth_db, backup
from cerebrum.history import recorder
from cerebrum.history.worker import history_folder
from cerebrum.notes.service import write_note
from cerebrum.settings import Settings


@pytest.fixture(name="settings")
def settings_fixture(tmp_path: Path) -> Settings:
    main, work = tmp_path / "main", tmp_path / "work"
    for folder in (main, work):
        folder.mkdir()
    return Settings.model_validate(
        {
            "cerebrum_vault_path": main,
            "cerebrum_vaults": [{"name": "work", "path": str(work)}],
            "cerebrum_vaults_dir": tmp_path / "made",
            "cerebrum_index_path": tmp_path / "state" / "index.sqlite3",
            "cerebrum_auth_db_path": tmp_path / "state" / "auth.sqlite3",
            "auth_jwt_secret": "x" * 32,
            "auth_setup_token": "y" * 32,
        }
    )


def _unpacked(settings: Settings, to: Path) -> tuple[Path, list[str]]:
    archive = io.BytesIO()
    problems = backup.back_up(settings, archive)
    archive.seek(0)
    with tarfile.open(fileobj=archive) as opened:
        opened.extractall(to, filter="data")
    return to, problems


def test_what_is_in_it(settings: Settings, tmp_path: Path) -> None:
    root = settings.cerebrum_vault_path
    write_note(root, "a/b.md", "one")
    (root / "a" / "b.attachments").mkdir()
    (root / "a" / "b.attachments" / "x.png").write_bytes(b"\0\1")
    (root / "empty").mkdir()
    (root / "link.md").symlink_to("a/b.md")
    os.link(root / "a" / "b.md", root / "twin.md")
    write_note(tmp_path / "work", "w.md", "two")
    state = tmp_path / "work" / ".cerebrum"
    state.mkdir()
    (state / "index.sqlite3").write_text("made again")
    (tmp_path / "made" / "new").mkdir(parents=True)
    write_note(tmp_path / "made" / "new", "n.md", "three")
    # Removed in the app, which keeps its notes.
    (tmp_path / "made" / "old").mkdir()
    write_note(tmp_path / "made" / "old", "o.md", "four")
    accounts = auth_db.connect(settings.auth_db_path)
    with accounts:
        accounts.executemany(
            "INSERT INTO vaults (key, source, created_at, removed_at)"
            " VALUES (?, 'runtime', '2026', ?)",
            [("new", None), ("old", "2026-01-01"), ("gone", "2026-01-01")],
        )

    # The server still has the database open, with this only in its `-wal`.
    out, problems = _unpacked(settings, tmp_path / "out")
    accounts.close()

    assert not problems
    found = sorted(file.relative_to(out).as_posix() for file in out.rglob("*"))
    assert [name for name in found if not name.startswith("vault/")] == [
        "data",
        "data/auth.sqlite3",
        "vault",
        "vaults",
        "vaults/new",
        "vaults/new/n.md",
        "vaults/old",
        "vaults/old/o.md",
        "vaults/work",
        "vaults/work/.cerebrum",
        "vaults/work/w.md",
    ]
    assert (out / "vault/a/b.attachments/x.png").read_bytes() == b"\0\1"
    assert (out / "vault/empty").is_dir()
    assert (out / "vault/link.md").readlink() == Path("a/b.md")
    assert (out / "vault/twin.md").read_text() == (root / "a/b.md").read_text()
    copy = out / "data/auth.sqlite3"
    assert copy.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(copy)) as db:
        assert db.execute("SELECT count(*) FROM vaults").fetchone() == (3,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_the_history_works_after_a_restore(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    root = settings.cerebrum_vault_path
    folder = history_folder(settings.vault_configs()[0])
    recorder.attach(root, folder)
    history = recorder.history_of(root)
    assert history is not None
    write_note(root, "a.md", "committed")
    history.commit()
    write_note(root, "a.md", "waiting")
    add_file = backup.Backup._add_file  # pylint: disable=protected-access
    left = [1]

    def while_git_works(self: backup.Backup, file: Path, name: str) -> None:
        if "/objects/" in name and left:
            left.pop()
            write_note(root, "b.md", "during the copy")
            history.commit()
            raise FileNotFoundError(file)
        add_file(self, file, name)

    monkeypatch.setattr(backup.Backup, "_add_file", while_git_works)
    out, problems = _unpacked(settings, tmp_path / "out")
    recorder.detach(root)
    assert not problems

    subprocess.run(
        ["git", "-C", out / "data/index.sqlite3-history/notes.git", "fsck", "--strict"],
        check=True,
        env={**os.environ, "GIT_CONFIG_COUNT": "1"}
        | {"GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"},
    )
    recorder.attach(out / "vault", out / "data/index.sqlite3-history")
    again = recorder.history_of(out / "vault")
    assert again is not None
    again.commit()
    texts = [again.text(one.id, "a.md") for one in again.versions("a.md", None, 9)]
    recorder.detach(out / "vault")
    assert [b"waiting" in (text or b"") for text in texts] == [True, False]


def test_what_is_missing_is_said(settings: Settings, tmp_path: Path) -> None:
    write_note(settings.cerebrum_vault_path, "a.md", "one")
    (tmp_path / "work").rmdir()
    out, problems = _unpacked(settings, tmp_path / "out")
    assert (out / "vault/a.md").is_file()
    assert len(problems) == 2
    assert "auth.sqlite3" in problems[0]
    assert "work is not there" in problems[1]


def _meanwhile(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[Path, int], None]
) -> None:
    """Call `change` with every file read for the archive, once it is, and how
    often it was read."""
    copy = shutil.copyfileobj
    times: Counter[Path] = Counter()

    def copyfileobj(source: BinaryIO, target: BinaryIO) -> None:
        copy(source, target)
        file = Path(source.name)
        times[file] += 1
        change(file, times[file])

    monkeypatch.setattr(shutil, "copyfileobj", copyfileobj)


def test_a_file_that_changes_while_it_is_read_is_copied_whole(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    root = settings.cerebrum_vault_path
    for name in ("a.md", "b.md", "c.md"):
        (root / name).write_text("long " * 5000)

    def change(file: Path, times: int) -> None:
        if file.name == "a.md" and times == 1:
            file.write_text("")  # a save, before it has written
        elif file.name == "a.md" and times == 2:
            file.write_text("short")
        elif file.name == "b.md":
            file.write_text(f"another {times}")

    _meanwhile(monkeypatch, change)
    monkeypatch.setattr(backup, "_PAUSE", 0)
    out, problems = _unpacked(settings, tmp_path / "out")
    assert (out / "vault/a.md").read_text() == "short"
    assert (out / "vault/c.md").read_text() == "long " * 5000
    assert problems == [f"{root / 'b.md'} changed at every try"]


def test_a_note_moved_during_the_copy_is_in_it(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    root = settings.cerebrum_vault_path
    for folder in ("one", "two"):
        (root / folder).mkdir()
        (root / folder / "stays.md").write_text(folder)
        (root / folder / "moves.md").write_text(f"from {folder}")
    moved: list[Path] = []

    def change(file: Path, _: int) -> None:
        # From the folder still to be read to the one being read.
        if file.name == "stays.md" and not moved:
            other = root / ("two" if file.parent.name == "one" else "one")
            moved.append((other / "moves.md").rename(file.parent / "new.md"))

    _meanwhile(monkeypatch, change)
    out, problems = _unpacked(settings, tmp_path / "out")
    assert not problems
    copy = out / "vault" / moved[0].relative_to(root)
    assert copy.read_text() == moved[0].read_text()


def test_histories_with_the_same_file_name_are_kept_apart(
    settings: Settings, tmp_path: Path
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    index = tmp_path / "state/work/index.sqlite3"
    work = settings.cerebrum_vaults[0].model_copy(update={"index_path": index})
    settings.cerebrum_vaults = [work]
    settings.cerebrum_index_path = tmp_path / "elsewhere/index.sqlite3"
    for config in settings.vault_configs():
        recorder.attach(config.root, history_folder(config))
        write_note(config.root, "a.md", "one")
        recorder.detach(config.root)
    out, problems = _unpacked(settings, tmp_path / "out")
    assert not problems
    for place in ("data/work", "other/default"):
        assert (out / place / "index.sqlite3-history/notes.git/HEAD").is_file()


def test_old_versions_cleared_out_during_the_copy(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    root = settings.cerebrum_vault_path
    folder = history_folder(settings.vault_configs()[0])
    recorder.attach(root, folder)
    write_note(root, "a.md", "one")
    recorder.detach(root)
    shallow = folder / "notes.git" / "shallow"
    heads: list[Path] = []

    def change(file: Path, times: int) -> None:
        if file.name == "HEAD":
            heads.append(file)
            if times == 1:
                shallow.write_text("0" * 40)

    _meanwhile(monkeypatch, change)
    _, problems = _unpacked(settings, tmp_path / "out")
    assert not problems
    assert len(heads) == 2


def test_a_history_without_its_repository_is_said(
    settings: Settings, tmp_path: Path
) -> None:
    auth_db.connect(settings.auth_db_path).close()
    folder = history_folder(settings.vault_configs()[0])
    recorder.attach(settings.cerebrum_vault_path, folder)
    recorder.detach(settings.cerebrum_vault_path)
    shutil.rmtree(folder / "notes.git")
    _, problems = _unpacked(settings, tmp_path / "out")
    assert problems == [f"{folder / 'notes.git'} is not there"]
