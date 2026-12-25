from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from cerebrum import whole_files
from cerebrum.notes.service import read_note, write_note
from cerebrum.whole_files import write_whole


def _names(folder: Path) -> list[str]:
    return sorted(os.listdir(folder))


def test_a_file_is_replaced_and_keeps_its_permissions(tmp_path: Path) -> None:
    file = tmp_path / "a.md"
    write_whole(file, b"one")
    file.chmod(0o640)
    os.utime(file, (1, 1))
    before = file.stat()

    write_whole(file, b"two")

    assert file.read_bytes() == b"two"
    after = file.stat()
    assert after.st_ino != before.st_ino
    assert after.st_mode == before.st_mode
    assert after.st_mtime > 1
    assert _names(tmp_path) == ["a.md"]


def test_a_full_disk_leaves_the_note_as_it_was(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "the only copy")

    def full(self: Path, target: Path) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "replace", full)
    with pytest.raises(OSError, match="No space"):
        write_note(vault, "a.md", "newer")
    assert read_note(vault, "a.md").content.endswith("the only copy\n")
    assert _names(vault) == ["a.md"]


@pytest.mark.parametrize("number", [errno.EBUSY, errno.EACCES, errno.EINVAL])
def test_a_file_that_cannot_be_replaced_is_written_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    file = tmp_path / "a.md"
    file.write_bytes(b"one")
    inode = file.stat().st_ino

    def refused(self: Path, target: Path) -> Path:
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(Path, "replace", refused)
    write_whole(file, b"two")
    assert (file.read_bytes(), file.stat().st_ino) == (b"two", inode)
    assert _names(tmp_path) == ["a.md"]


@pytest.mark.parametrize("step", ["_write_new", "_look_like"])
def test_a_step_that_fails_decides_by_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    file = tmp_path / "a.md"
    file.write_bytes(b"one")
    number = errno.ENOSPC

    def fails(*_: object, **__: object) -> None:
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(whole_files, step, fails)
    with pytest.raises(OSError, match="No space"):
        write_whole(file, b"two")
    assert file.read_bytes() == b"one"

    number = errno.EINVAL
    write_whole(file, b"two")
    assert file.read_bytes() == b"two"
    assert _names(tmp_path) == ["a.md"]


def test_a_read_only_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.md"
    file.write_bytes(b"one")
    original = os.open

    def refuse(path: Path, flags: int, mode: int = 0o777) -> int:
        # The tests may run as root, who can write to any file.
        if path == file:
            raise PermissionError(errno.EACCES, "Permission denied")
        return original(path, flags, mode)

    monkeypatch.setattr(os, "open", refuse)
    with pytest.raises(PermissionError):
        write_whole(file, b"two")
    assert file.read_bytes() == b"one"


def test_nobody_else_can_read_the_text_of_a_private_note_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "a.md"
    file.write_bytes(b"one")
    file.chmod(0o600)
    modes: list[int] = []
    original = os.fsync

    def look(descriptor: int) -> None:
        modes.append(os.fstat(descriptor).st_mode & 0o777)
        original(descriptor)

    monkeypatch.setattr(os, "fsync", look)
    write_whole(file, b"two")
    assert modes == [0o600]


def test_a_link_is_followed(tmp_path: Path) -> None:
    file, link = tmp_path / "a.md", tmp_path / "link.md"
    file.write_bytes(b"one")
    link.symlink_to("a.md")
    write_whole(link, b"two")
    assert link.is_symlink()
    assert file.read_bytes() == b"two"


def test_both_names_of_a_file_get_the_new_text(tmp_path: Path) -> None:
    file, other = tmp_path / "a.md", tmp_path / "b.md"
    file.write_bytes(b"one")
    other.hardlink_to(file)
    write_whole(file, b"two")
    assert other.read_bytes() == b"two"


def test_what_a_kill_left_behind_is_replaced(tmp_path: Path) -> None:
    file, outside = tmp_path / "a.md", tmp_path / "outside.txt"
    outside.write_bytes(b"not mine")
    write_whole(file, b"one")
    seen: list[str] = []
    original = Path.replace
    with pytest.MonkeyPatch.context() as patch:

        def note_name(self: Path, target: Path) -> Path:
            seen.append(self.name)
            return original(self, target)

        patch.setattr(Path, "replace", note_name)
        write_whole(file, b"two")
    # A link with that name isn't followed.
    (tmp_path / seen[0]).symlink_to(outside)
    write_whole(file, b"three")
    assert outside.read_bytes() == b"not mine"
    assert file.read_bytes() == b"three"
    assert _names(tmp_path) == ["a.md", "outside.txt"]


def test_a_note_that_is_a_link_stays_one(vault: Path) -> None:
    write_note(vault, "real.md", "one")
    (vault / "link.md").symlink_to(vault / "real.md")
    write_note(vault, "link.md", "two")
    assert (vault / "link.md").is_symlink()
    assert "two" in (vault / "real.md").read_text(encoding="utf-8")
