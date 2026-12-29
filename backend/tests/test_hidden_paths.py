"""No note is saved where it would appear in no list: hidden folders."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cerebrum.notes.service import (
    InvalidNotePathError,
    delete_note,
    edit_note_text,
    iter_note_paths,
    modify_note,
    move_note,
    read_note,
    write_note,
)


def test_an_editors_deleted_note_can_be_read_and_moved_out(vault: Path) -> None:
    (vault / ".trash").mkdir()
    (vault / ".trash" / "a.md").write_text("text", encoding="utf-8")

    assert read_note(vault, ".trash/a.md").content == "text"
    with pytest.raises(InvalidNotePathError):
        modify_note(vault, ".trash/a.md", lambda text: text)
    with pytest.raises(InvalidNotePathError):
        move_note(vault, ".trash/a.md", ".trash/b.md")
    move_note(vault, ".trash/a.md", "back.md")
    assert list(iter_note_paths(vault)) == ["back.md"]


@pytest.mark.parametrize(
    "path", [".cerebrum/x.md", ".Cerebrum/x.md", "a/../.cerebrum/x.md"]
)
def test_no_note_is_read_or_deleted_under_the_servers_folder(
    vault: Path, path: str
) -> None:
    (vault / ".cerebrum").mkdir(exist_ok=True)
    (vault / ".cerebrum" / "x.md").write_text("x", encoding="utf-8")

    for use in (read_note, delete_note):
        with pytest.raises(InvalidNotePathError):
            use(vault, path)


def test_dots_that_stay_out_of_hidden_folders_are_accepted(vault: Path) -> None:
    for path in ("./a.md", "x/../b.md", "sub/v1.2.md"):
        write_note(vault, path, "text")

    assert list(iter_note_paths(vault)) == ["a.md", "b.md", "sub/v1.2.md"]


def test_a_link_to_a_hidden_folder_takes_no_new_notes(vault: Path) -> None:
    (vault / ".obsidian").mkdir()
    (vault / "linked").symlink_to(vault / ".obsidian")

    (vault / ".obsidian" / "old.md").write_text("old", encoding="utf-8")

    for path in ("linked/x.md", "linked/old.md"):
        with pytest.raises(InvalidNotePathError):
            write_note(vault, path, "text")


def test_a_visible_link_to_a_hidden_note_can_be_saved(vault: Path) -> None:
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "x.md").write_text("old", encoding="utf-8")
    (vault / "seen.md").symlink_to(vault / ".obsidian" / "x.md")

    write_note(vault, "seen.md", "new")

    assert list(iter_note_paths(vault)) == ["seen.md"]
    assert read_note(vault, "seen.md").content.endswith("new\n")


def test_a_link_into_the_servers_folder_is_not_listed(vault: Path) -> None:
    (vault / ".cerebrum").mkdir(exist_ok=True)
    (vault / ".cerebrum" / "x.md").write_text("x", encoding="utf-8")
    (vault / "seen.md").symlink_to(vault / ".cerebrum" / "x.md")

    assert not list(iter_note_paths(vault))


@pytest.mark.parametrize("exists", [True, False])
def test_a_line_edit_in_a_hidden_folder_is_refused(vault: Path, exists: bool) -> None:
    (vault / ".x").mkdir()
    if exists:
        (vault / ".x" / "a.md").write_text("- [ ] a\n", encoding="utf-8")

    with pytest.raises(InvalidNotePathError):
        edit_note_text(vault, ".x/a.md", str.upper, create_with="new")

    assert (vault / ".x" / "a.md").exists() is exists


def test_an_existing_note_with_a_backslash_can_be_edited_and_renamed(
    vault: Path,
) -> None:
    (vault / "mem\\win.md").write_text("old", encoding="utf-8")

    write_note(vault, "mem\\win.md", "new")
    move_note(vault, "mem\\win.md", "win.md")

    assert read_note(vault, "win.md").content.endswith("new\n")
    for path in ("a\\b.md", "a\tb.md", "a\x7f.md", "a\0.md"):
        with pytest.raises(InvalidNotePathError):
            write_note(vault, path, "text")


def test_a_name_that_is_not_utf_8_is_left_out(vault: Path) -> None:
    (vault / "a.md").touch()
    for odd in (b"/od\xffd.md", b"/f\xff/b.md"):
        note = Path(os.fsdecode(os.fsencode(vault) + odd))
        note.parent.mkdir(exist_ok=True)
        note.touch()
    assert list(iter_note_paths(vault)) == ["a.md"]
