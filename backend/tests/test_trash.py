"""The trash: a delete that can be undone, the restore, and the purge."""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cerebrum.notes import trash
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    move_note,
    write_note,
)
from cerebrum.notes.trash import (
    discard_note,
    in_trash,
    list_trash,
    purge_expired,
    purge_note,
    restore_note,
    restores_to,
)

_AT = datetime(2026, 12, 25, 10, 30, 0, tzinfo=UTC)
_FOLDER = ".trash/20261225T103000Z"


@pytest.fixture(autouse=True)
def now(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    def stand_in(moment: datetime) -> None:
        monkeypatch.setattr(trash, "_now", lambda: moment)

    stand_in(_AT)
    return stand_in


def _put(vault: Path, path: str, content: bytes) -> Path:
    file = vault / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)
    return file


def _delete(vault: Path, path: str) -> str:
    trashed = discard_note(vault, path, retention_days=30)
    assert trashed is not None
    return trashed


@contextmanager
def _refused(reason: str) -> Iterator[None]:
    with pytest.raises(InvalidNotePathError) as refused:
        yield
    assert reason in (refused.value.reason or "")


def _files(vault: Path) -> dict[str, bytes]:
    return {
        file.relative_to(vault).as_posix(): file.read_bytes()
        for file in vault.rglob("*")
        if file.is_file() and ".cerebrum" not in file.parts
    }


@pytest.mark.parametrize(
    "content",
    [
        b"See [c](../c.md) and ![](x.attachments/1.png)\r\n",
        b"---\ntitle: [broken\n---\nbody",
        b"\xff\xfe not utf-8",
    ],
)
def test_a_restored_note_is_the_deleted_one_byte_for_byte(
    vault: Path, content: bytes
) -> None:
    _put(vault, "a/x.md", content)
    _put(vault, "a/x.attachments/1.png", b"image")
    _put(vault, "Other.md", b"See [x](a/x.md) and [[x]].")
    before = _files(vault)

    trashed = _delete(vault, "a/x.md")

    assert trashed == f"{_FOLDER}/a/x.md"
    assert _files(vault) == {
        f"{_FOLDER}/a/x.md": content,
        f"{_FOLDER}/a/x.attachments/1.png": b"image",
        "Other.md": before["Other.md"],
    }
    assert restore_note(vault, trashed) == "a/x.md"
    assert _files(vault) == before
    assert not list((vault / ".trash").iterdir())


def test_an_odd_spelling_of_a_path_goes_to_the_same_place(vault: Path) -> None:
    _put(vault, "a.md", b"x")

    trashed = _delete(vault, "b/..//a.md")

    assert trashed == f"{_FOLDER}/a.md"
    assert restore_note(vault, trashed.replace("/a.md", "/./a.md")) == "a.md"


def test_notes_deleted_in_one_second_each_get_a_folder(vault: Path) -> None:
    paths = []
    for text in (b"one", b"two", b"three"):
        _put(vault, "a.md", text)
        paths.append(_delete(vault, "a.md"))

    assert paths == [f"{_FOLDER}{suffix}/a.md" for suffix in ("", "-2", "-3")]
    assert [(vault / path).read_bytes() for path in paths] == [b"one", b"two", b"three"]


def test_many_deletes_and_restores_at_once_lose_nothing(vault: Path) -> None:
    paths = [f"n{i}.md" for i in range(40)]
    for path in paths:
        _put(vault, path, path.encode())

    with ThreadPoolExecutor(8) as pool:
        trashed = list(pool.map(lambda path: _delete(vault, path), paths))
        list(pool.map(lambda path: restore_note(vault, path), trashed))

    assert _files(vault) == {path: path.encode() for path in paths}


def test_a_restore_onto_a_taken_path_loses_nothing(vault: Path) -> None:
    _put(vault, "a.md", b"old")
    trashed = _delete(vault, "a.md")
    _put(vault, "a.md", b"new")

    with pytest.raises(NoteAlreadyExistsError):
        restore_note(vault, trashed)

    assert _files(vault) == {trashed: b"old", "a.md": b"new"}


@pytest.mark.parametrize("restoring", [False, True])
def test_a_note_goes_back_when_its_attachments_cannot_move(
    vault: Path, monkeypatch: pytest.MonkeyPatch, restoring: bool
) -> None:
    _put(vault, "sub/a.md", b"text")
    _put(vault, "sub/a.attachments/1.png", b"image")
    trashed = _delete(vault, "sub/a.md") if restoring else ""
    before = _files(vault)

    rename = Path.rename

    def fail(self: Path, target: Path) -> Path:
        if self.name == "a.attachments":
            raise OSError("disk full")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError, match="disk full"):
        if restoring:
            restore_note(vault, trashed)
        else:
            _delete(vault, "sub/a.md")

    assert _files(vault) == before
    if not restoring:
        assert not list((vault / ".trash").iterdir())


def test_a_delete_checks_the_version_and_the_note(vault: Path) -> None:
    _put(vault, "a.md", b"x")

    with pytest.raises(NoteVersionConflictError):
        discard_note(vault, "a.md", retention_days=30, expected_version="stale")
    with pytest.raises(NoteNotFoundError):
        _delete(vault, "b.md")

    assert _files(vault) == {"a.md": b"x"}
    assert not (vault / ".trash").exists()


def test_a_note_in_the_trash_is_deleted_by_a_purge_only(vault: Path) -> None:
    _put(vault, "a.md", b"x")
    trashed = _delete(vault, "a.md")
    (vault / "seen.md").symlink_to(vault / trashed)

    for path in (trashed, "x/../" + trashed, "seen.md"):
        for days in (0, 30):
            with _refused("trash"):
                discard_note(vault, path, retention_days=days)
    assert (vault / trashed).exists()

    purge_note(vault, trashed)
    assert not list((vault / ".trash").iterdir())


def test_a_retention_of_zero_deletes_for_good(vault: Path) -> None:
    _put(vault, "a.md", b"x")
    _put(vault, "a.attachments/1.png", b"image")

    assert discard_note(vault, "a.md", retention_days=0) is None
    assert not _files(vault)


@pytest.mark.parametrize(
    "path", ["a.md", ".trash/a.md", ".trash/20261399T000000Z/a.md", f"{_FOLDER}"]
)
def test_only_deleted_notes_are_restored_or_purged(vault: Path, path: str) -> None:
    _put(vault, "a.md", b"x")
    _put(vault, ".trash/a.md", b"an editor's")

    for use in (restore_note, purge_note):
        with pytest.raises(InvalidNotePathError):
            use(vault, path)

    assert len(_files(vault)) == 2


def test_the_purge_removes_only_old_folders_named_after_a_time(
    vault: Path,
    now: Callable[[datetime], None],
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    _put(outside, "keep.md", b"outside")
    _put(vault, "old.md", b"x")
    old = _delete(vault, "old.md")
    (vault / old).with_name("link").symlink_to(outside)
    for kept in (
        ".trash/editor.md",
        ".trash/20200101/x.md",
        ".trash/20200101T000000Z.md",
        ".trash/20200101T000000Z-01/x.md",
        ".trash/20201399T000000Z/x.md",
        ".trash/sub/20200101T000000Z/x.md",
    ):
        _put(vault, kept, b"theirs")
    (vault / ".trash" / "20200101T000000Z").symlink_to(outside)
    theirs = {path: text for path, text in _files(vault).items() if path != old}
    now(datetime(2027, 1, 24, 10, 29, 59, tzinfo=UTC))
    _put(vault, "new.md", b"y")
    new = _delete(vault, "new.md")

    assert purge_expired(vault, 30) == 0
    now(datetime(2027, 1, 24, 10, 30, 1, tzinfo=UTC))
    assert purge_expired(vault, 0) == 0
    assert purge_expired(vault, 30) == 1

    assert _files(vault) == {**theirs, new: b"y"}
    assert (outside / "keep.md").exists()


def test_a_trash_that_leads_out_of_the_vault_is_left_alone(
    vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    _put(outside, "20200101T000000Z/x.md", b"theirs")
    (vault / ".trash").symlink_to(outside)
    _put(vault, "a.md", b"x")

    with _refused("must be a folder"):
        _delete(vault, "a.md")

    assert purge_expired(vault, 30) == 0
    assert list_trash(vault, 10, retention_days=30).total == 0
    assert (vault / "a.md").exists() and len(list(outside.rglob("*.md"))) == 1


def test_the_list_gives_the_last_deleted_first(
    vault: Path, now: Callable[[datetime], None]
) -> None:
    for number, path in enumerate(("b.md", "a/x.md", "c.md")):
        now(_AT.replace(minute=number))
        _put(vault, path, b"x")
        _delete(vault, path)
    _put(vault, ".trash/editor.md", b"theirs")

    listed = list_trash(vault, 2, retention_days=7)

    assert (listed.total, listed.retention_days) == (3, 7)
    assert [note.original_path for note in listed.notes] == ["c.md", "a/x.md"]
    assert listed.notes[0].deleted_at == _AT.replace(minute=2)
    assert restore_note(vault, listed.notes[1].path) == "a/x.md"


def _two_disks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `.trash/` a disk of its own: no rename leads into or out of it."""
    rename = os.rename

    def across(old: Path, new: Path) -> None:
        if (".trash" in Path(old).parts) != (".trash" in Path(new).parts):
            raise OSError(errno.EXDEV, "cross-device link")
        rename(old, new)

    monkeypatch.setattr(os, "rename", across)


def test_a_trash_on_another_disk_works_the_same(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _put(vault, "a.md", b"x")
    _put(vault, "a.attachments/sub/1.png", b"image")
    os.utime(file, (1_000_000, 1_000_000))
    before = _files(vault)
    _two_disks(monkeypatch)

    trashed = _delete(vault, "a.md")

    folder = trashed.removesuffix("/a.md")
    assert _files(vault) == {f"{folder}/{path}": raw for path, raw in before.items()}
    restore_note(vault, trashed)
    assert _files(vault) == before
    assert (vault / "a.md").stat().st_mtime == 1_000_000


@pytest.mark.parametrize("copy", ["copy2", "copytree"])
def test_a_copy_cut_short_leaves_everything_where_it_was(
    vault: Path, monkeypatch: pytest.MonkeyPatch, copy: str
) -> None:
    _put(vault, "a.md", b"long text")
    _put(vault, "a.attachments/1.png", b"image")
    trashed = _delete(vault, "a.md")
    before = _files(vault)
    _two_disks(monkeypatch)
    whole = getattr(shutil, copy)

    def cut_short(old: Path, new: Path, **options: bool) -> None:
        # Only out of the trash: the way back has to work.
        if ".trash" not in Path(old).parts:
            whole(old, new, **options)
            return
        Path(new).write_bytes(b"lo")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, copy, cut_short)
    with pytest.raises(OSError, match="disk full"):
        restore_note(vault, trashed)

    assert _files(vault) == before


@pytest.mark.parametrize("path", ["../vault/a.md", "x/../../vault/a.md", "absolute"])
def test_a_path_that_leaves_the_vault_and_comes_back_is_refused(
    vault: Path, path: str
) -> None:
    _put(vault, "a.md", b"x")
    if path == "absolute":
        path = str(vault / "a.md")

    with pytest.raises(InvalidNotePathError):
        _delete(vault, path)

    assert _files(vault) == {"a.md": b"x"}


def test_a_restore_joins_an_attachments_folder_that_is_there(vault: Path) -> None:
    _put(vault, "a.md", b"x")
    for name in ("same.png", "sub/deep.png", "gone.png"):
        _put(vault, f"a.attachments/{name}", name.encode())
    before = _files(vault)
    trashed = _delete(vault, "a.md")
    _put(vault, "a.attachments/same.png", b"same.png")
    _put(vault, "a.attachments/sub/new.png", b"new")

    restore_note(vault, trashed)

    assert _files(vault) == {**before, "a.attachments/sub/new.png": b"new"}
    assert not list((vault / ".trash").iterdir())


def test_a_restore_never_replaces_another_attachment(vault: Path) -> None:
    _put(vault, "a.md", b"x")
    _put(vault, "a.attachments/0.png", b"zero")
    _put(vault, "a.attachments/1.png", b"old")
    trashed = _delete(vault, "a.md")
    _put(vault, "a.attachments/1.png", b"new")
    before = _files(vault)

    with _refused("another file named 1.png"):
        restore_note(vault, trashed)

    assert _files(vault) == before


def test_a_restore_is_refused_where_a_file_has_a_folders_name(vault: Path) -> None:
    _put(vault, "d/a.md", b"x")
    trashed = _delete(vault, "d/a.md")
    (vault / "d").rmdir()
    _put(vault, "d", b"a file")

    with _refused("name of one of the note's folders"):
        restore_note(vault, trashed)

    assert _files(vault) == {trashed: b"x", "d": b"a file"}


def test_a_linked_attachments_folder_stays_a_link(
    vault: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    pictures = tmp_path_factory.mktemp("pictures")
    _put(pictures, "1.png", b"image")
    _put(vault, "a.md", b"x")
    link = vault / "a.attachments"
    link.symlink_to(pictures)

    trashed = _delete(vault, "a.md")
    assert not os.path.lexists(link)
    restore_note(vault, trashed)
    assert link.readlink() == pictures

    purge_note(vault, _delete(vault, "a.md"))
    assert not os.path.lexists(link)
    assert (pictures / "1.png").exists()


def test_a_purge_while_notes_are_restored_loses_no_image(
    vault: Path, now: Callable[[datetime], None]
) -> None:
    now(_AT.replace(year=2020))
    for number in range(60):
        _put(vault, f"{number}.md", b"x")
        _put(vault, f"{number}.attachments/1.png", b"image")
    trashed = [_delete(vault, f"{number}.md") for number in range(60)]
    now(_AT)

    def restored(path: str) -> str | None:
        try:
            return restore_note(vault, path)
        except NoteNotFoundError:
            return None

    with ThreadPoolExecutor(8) as pool:
        purges = [pool.submit(purge_expired, vault, 30) for _ in range(4)]
        back = [path for path in pool.map(restored, trashed) if path]
        for purge in purges:
            purge.result()
    purge_expired(vault, 30)

    images = [path.replace(".md", ".attachments/1.png") for path in back]
    assert sorted(_files(vault)) == sorted([*back, *images])


def test_a_folder_that_cannot_be_removed_does_not_stop_the_purge(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for year in (2018, 2019, 2020):
        _put(vault, f".trash/{year}0101T000000Z/a.md", b"x")
    remove = shutil.rmtree

    def rmtree(folder: Path) -> None:
        if "2018" in folder.name:
            raise PermissionError("not yours")
        remove(folder)

    monkeypatch.setattr(shutil, "rmtree", rmtree)

    assert purge_expired(vault, 30) == 2
    assert list(_files(vault)) == [".trash/20180101T000000Z/a.md"]


def test_a_link_in_the_trash_never_leads_to_a_live_note(vault: Path) -> None:
    _put(vault, "live/a.md", b"x")
    (vault / ".trash").mkdir()
    (vault / ".trash/20200101T000000Z").symlink_to(vault / "live")

    for use in (restore_note, purge_note):
        with _refused("A link in the trash"):
            use(vault, ".trash/20200101T000000Z/a.md")

    (vault / ".trash/20200101T000000Z").unlink()
    (vault / ".trash").rmdir()
    (vault / ".trash").symlink_to(vault / "live")
    with _refused("must be a folder"):
        _delete(vault, "live/a.md")
    assert (vault / "live/a.md").exists()


def test_a_note_moved_to_the_trash_by_hand_is_not_sent_to_a_purge(vault: Path) -> None:
    _put(vault, ".trash/a.md", b"x")

    with _refused("move it out first"):
        _delete(vault, ".trash/a.md")


def test_which_paths_are_in_the_trash(vault: Path) -> None:
    _put(vault, "a.md", b"x")
    trashed = _delete(vault, "a.md")
    (vault / "seen.md").symlink_to(vault / trashed)

    for path in (trashed, ".Trash/x.md", "x/../.trash/y.md", "seen.md"):
        assert in_trash(vault, path), path
    for path in ("a.md", "trash/a.md", "x/.trash/a.md", "../.trash/a.md", "a\0.md"):
        assert not in_trash(vault, path), path


def test_a_move_out_of_the_trash_is_a_restore_to_the_same_path(vault: Path) -> None:
    write_note(vault, "a.md", "x")
    trashed = _delete(vault, "a.md")

    assert restores_to(trashed, "a.md")
    assert not restores_to(".trash/a.md", "a.md")
    with _refused("only go back to 'a.md'"):
        restores_to(trashed, "b.md")
    write_note(vault, "b.md", "y")
    with _refused("delete a note"):
        move_note(vault, "b.md", ".trash/b.md")
