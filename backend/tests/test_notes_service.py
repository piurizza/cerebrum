from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

import cerebrum.notes.service as notes_service_module
from cerebrum.attachments.service import attachment_dir_for_note
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    delete_note,
    edit_note_text,
    iter_note_paths,
    modify_note,
    move_note,
    read_note,
    resolve_note_path,
    retarget_note_links,
    vault_folder_ids,
    write_note,
)
from cerebrum.notes.trash import discard_note, restore_note
from cerebrum.whole_files import write_whole


def test_write_then_read_note(vault: Path) -> None:
    write_note(vault, "note.md", "---\ntitle: Hello\n---\nBody.\n")

    note = read_note(vault, "note.md")

    assert note.title == "Hello"
    assert note.created is not None
    assert note.updated is not None
    assert "Body." in note.content


def test_write_note_creates_parent_directories(vault: Path) -> None:
    write_note(vault, "folder/nested/note.md", "content")

    assert (vault / "folder" / "nested" / "note.md").is_file()


def test_write_note_sets_created_once_and_updates_updated(vault: Path) -> None:
    first = write_note(vault, "note.md", "---\ntitle: A\n---\nBody")
    second = write_note(vault, "note.md", first.content.replace("Body", "Body v2"))

    assert second.created == first.created
    assert second.updated >= first.updated  # type: ignore[operator]


def test_read_note_missing_raises(vault: Path) -> None:
    with pytest.raises(NoteNotFoundError):
        read_note(vault, "missing.md")


def test_resolve_note_path_rejects_traversal(vault: Path) -> None:
    with pytest.raises(InvalidNotePathError):
        read_note(vault, "../outside.md")


def test_resolve_note_path_rejects_non_markdown(vault: Path) -> None:
    with pytest.raises(InvalidNotePathError):
        read_note(vault, "note.txt")


def test_delete_note_removes_file(vault: Path) -> None:
    write_note(vault, "note.md", "content")

    delete_note(vault, "note.md")

    with pytest.raises(NoteNotFoundError):
        read_note(vault, "note.md")


def test_delete_missing_note_raises(vault: Path) -> None:
    with pytest.raises(NoteNotFoundError):
        delete_note(vault, "missing.md")


def test_iter_note_paths_lists_only_markdown(vault: Path) -> None:
    write_note(vault, "a.md", "content")
    write_note(vault, "sub/b.md", "content")
    (vault / "not-a-note.txt").write_text("ignored")

    assert set(iter_note_paths(vault)) == {"a.md", "sub/b.md"}


def test_iter_note_paths_skips_hidden_folders_and_files(vault: Path) -> None:
    write_note(vault, "a.md", "content")
    for hidden in (
        ".git/README.md",
        ".obsidian/x.md",
        ".trash/y.md",
        ".hidden.md",
        "a/.b/c.md",
        ".cerebrum/decoy.md",
    ):
        (vault / hidden).parent.mkdir(parents=True, exist_ok=True)
        (vault / hidden).write_text("content", encoding="utf-8")

    assert list(iter_note_paths(vault)) == ["a.md"]


@pytest.mark.parametrize(
    ("new_path", "link"),
    [
        ("a/new.md", "new.md#Part"),
        ("b/old.md", "old.md#Part"),
        ("b/new.md", "new.md#Part"),
    ],
)
def test_a_moved_notes_link_to_itself_follows_it(
    vault: Path, new_path: str, link: str
) -> None:
    (vault / "a").mkdir()
    (vault / "a" / "old.md").write_text("[Part](old.md#Part) [Other](other.md)\n")
    (vault / "a" / "other.md").write_text("x\n")

    note, _ = move_note(vault, "a/old.md", new_path)

    assert f"[Part]({link})" in note.content


def test_iter_note_paths_skips_symlinks_resolving_outside_the_vault(
    vault: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.env").write_text("AUTH_JWT_SECRET=x", encoding="utf-8")
    # Shares the vault's name as a prefix, so a string prefix check would
    # wrongly accept it.
    sibling = tmp_path / "vault-sibling"
    sibling.mkdir()
    (sibling / "other.md").write_text("other vault", encoding="utf-8")
    write_note(vault, "real.md", "content")
    (vault / "escape.md").symlink_to(outside / "secret.env")
    (vault / "sibling.md").symlink_to(sibling / "other.md")
    (vault / "alias.md").symlink_to(vault / "real.md")

    assert list(iter_note_paths(vault)) == ["alias.md", "real.md"]


def test_iter_note_paths_skips_symlink_loops_and_non_markdown_targets(
    vault: Path,
) -> None:
    # One bad link in the vault must not stop the whole scan (and with it,
    # startup).
    write_note(vault, "real.md", "content")
    (vault / "loop.md").symlink_to(vault / "loop.md")
    (vault / "settings.txt").write_text("not a note", encoding="utf-8")
    (vault / "text.md").symlink_to(vault / "settings.txt")

    assert list(iter_note_paths(vault)) == ["real.md"]


@pytest.mark.parametrize(
    "path", ["loop.md", "folder/a.md", "one.md", "folder/../out.md"]
)
def test_a_link_that_leads_in_a_circle_is_an_invalid_path(
    vault: Path, tmp_path: Path, path: str
) -> None:
    (tmp_path / "outside.md").write_text("private", encoding="utf-8")
    (vault / "out.md").symlink_to(tmp_path / "outside.md")
    (vault / "loop.md").symlink_to(vault / "loop.md")
    (vault / "folder").symlink_to(vault / "folder")
    (vault / "one.md").symlink_to("two.md")
    (vault / "two.md").symlink_to("one.md")

    with pytest.raises(InvalidNotePathError):
        resolve_note_path(vault, path)
    with pytest.raises(InvalidNotePathError):
        discard_note(vault, path, retention_days=30)


def test_iter_note_paths_skips_a_folder_deleted_while_it_is_walked(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The startup scan collects folder ids for the nesting check; a
    folder deleted between being listed and being entered must be left
    out, not stop the scan and with it startup."""
    write_note(vault, "a.md", "a")
    write_note(vault, "gone/b.md", "b")
    real_walk = notes_service_module.os.walk

    def walk_deleting_gone(top: str) -> object:
        for directory, folders, files in real_walk(top):
            if Path(directory).name == "gone":
                (Path(directory) / "b.md").unlink()
                Path(directory).rmdir()
            yield directory, folders, files

    monkeypatch.setattr(notes_service_module.os, "walk", walk_deleting_gone)
    folder_ids: set[tuple[int, int]] = set()

    paths = list(iter_note_paths(vault, folder_ids))

    assert paths == ["a.md"]
    assert len(folder_ids) == 1


def test_vault_folder_ids_walks_like_the_scan_and_survives_a_vanishing_folder(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folders-only walk for a vault startup doesn't scan: the same
    folders as the scan, hidden ones left out, and a folder deleted
    mid-walk left out rather than raised."""
    write_note(vault, "kept/a.md", "a")
    write_note(vault, "gone/b.md", "b")
    (vault / ".hidden").mkdir()
    scanned: set[tuple[int, int]] = set()
    list(iter_note_paths(vault, scanned))
    assert vault_folder_ids(vault) == scanned
    real_walk = notes_service_module.os.walk

    def walk_deleting_gone(top: str) -> object:
        for directory, folders, files in real_walk(top):
            if Path(directory).name == "gone":
                (Path(directory) / "b.md").unlink()
                Path(directory).rmdir()
            yield directory, folders, files

    monkeypatch.setattr(notes_service_module.os, "walk", walk_deleting_gone)

    assert len(vault_folder_ids(vault)) == 2  # the vault and kept/


def test_move_note_relocates_file_and_preserves_content(vault: Path) -> None:
    written = write_note(vault, "a.md", "---\ntitle: A\n---\nBody.\n")

    moved, retargeted = move_note(vault, "a.md", "folder/b.md")

    assert moved.path == "folder/b.md"
    assert moved.content == written.content
    assert moved.created == written.created
    assert not retargeted
    with pytest.raises(NoteNotFoundError):
        read_note(vault, "a.md")
    assert read_note(vault, "folder/b.md").content == written.content


def test_move_note_creates_destination_parent_directories(vault: Path) -> None:
    write_note(vault, "a.md", "content")

    move_note(vault, "a.md", "deep/nested/b.md")

    assert (vault / "deep" / "nested" / "b.md").is_file()


def test_move_note_missing_source_raises(vault: Path) -> None:
    with pytest.raises(NoteNotFoundError):
        move_note(vault, "missing.md", "target.md")


def test_move_note_existing_destination_raises(vault: Path) -> None:
    write_note(vault, "a.md", "content")
    write_note(vault, "b.md", "content")

    with pytest.raises(NoteAlreadyExistsError):
        move_note(vault, "a.md", "b.md")

    # The source must be untouched after a rejected move.
    assert read_note(vault, "a.md").content is not None


def test_move_note_rejects_invalid_destination(vault: Path) -> None:
    write_note(vault, "a.md", "content")

    with pytest.raises(InvalidNotePathError):
        move_note(vault, "a.md", "not-markdown.txt")


def test_move_note_rebases_its_own_relative_links(vault: Path) -> None:
    # "folder/a.md" links to "target.md", meaning "folder/target.md".
    write_note(vault, "folder/a.md", "See [T](target.md).")
    write_note(vault, "folder/target.md", "content")

    moved, _ = move_note(vault, "folder/a.md", "a.md")

    # Now at the root, the same absolute target needs the full path.
    assert "[T](folder/target.md)" in moved.content


def test_move_note_retargets_other_notes_incoming_links(vault: Path) -> None:
    write_note(vault, "linker.md", "See [B](b.md) for details.")
    write_note(vault, "b.md", "content")

    _, retargeted = move_note(vault, "b.md", "folder/b.md")

    assert retargeted == ["linker.md"]
    linker = read_note(vault, "linker.md")
    assert "[B](folder/b.md)" in linker.content
    assert "for details" in linker.content


def test_saves_moves_and_retargets_keep_unmanaged_frontmatter(vault: Path) -> None:
    obsidian_frontmatter = "---\naliases: [Bee]\ncssclasses: [wide]\n---\n"
    write_note(vault, "linker.md", f"{obsidian_frontmatter}See [B](b.md).")
    write_note(vault, "b.md", f"{obsidian_frontmatter}See [L](linker.md).")

    move_note(vault, "b.md", "folder/b.md")

    for path in ("linker.md", "folder/b.md"):
        content = read_note(vault, path).content
        assert "aliases: [Bee]" in content
        assert "cssclasses: [wide]" in content
        assert "title:" not in content
    assert "[B](folder/b.md)" in read_note(vault, "linker.md").content


def test_move_note_with_new_title_writes_the_title(vault: Path) -> None:
    write_note(vault, "b.md", "---\naliases: [Bee]\n---\nBody.")

    note, _ = move_note(vault, "b.md", "b.md", title="Renamed")

    assert "title: Renamed" in note.content
    assert "aliases: [Bee]" in note.content


def test_move_note_preserves_link_fragment(vault: Path) -> None:
    write_note(vault, "linker.md", "See [B](b.md#section).")
    write_note(vault, "b.md", "content")

    move_note(vault, "b.md", "folder/b.md")

    linker = read_note(vault, "linker.md")
    assert "[B](folder/b.md#section)" in linker.content


def test_move_note_does_not_touch_unrelated_links(vault: Path) -> None:
    write_note(vault, "linker.md", "See [C](c.md).")
    write_note(vault, "b.md", "content")
    write_note(vault, "c.md", "content")

    _, retargeted = move_note(vault, "b.md", "folder/b.md")

    assert not retargeted
    assert "[C](c.md)" in read_note(vault, "linker.md").content


def test_move_note_updates_title_alongside_path(vault: Path) -> None:
    write_note(vault, "a.md", "---\ntitle: Old Title\n---\nBody.\n")

    moved, _ = move_note(vault, "a.md", "folder/a.md", title="New Title")

    assert moved.title == "New Title"
    assert read_note(vault, "folder/a.md").title == "New Title"


def test_move_note_can_update_title_only_without_relocating(vault: Path) -> None:
    write_note(vault, "a.md", "---\ntitle: Old Title\n---\nBody.\n")

    moved, retargeted = move_note(vault, "a.md", "a.md", title="New Title")

    assert moved.path == "a.md"
    assert moved.title == "New Title"
    assert not retargeted
    assert read_note(vault, "a.md").title == "New Title"


def test_move_note_title_only_does_not_raise_already_exists(vault: Path) -> None:
    write_note(vault, "a.md", "content")

    # Same path is not a collision when nothing is relocating.
    move_note(vault, "a.md", "a.md", title="Renamed")


def test_move_note_relocates_attachment_dir_when_stem_unchanged(vault: Path) -> None:
    write_note(vault, "a.md", "![](a.attachments/abc123.png)")
    attachment_dir = attachment_dir_for_note(vault, "a.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    moved, _ = move_note(vault, "a.md", "folder/a.md")

    # Same stem, only the directory changed -- the attachment dir moves
    # alongside it under the same name, and the note's embedded relative
    # reference (relative to the note's own folder) is still correct
    # without any rewrite.
    old_dir = attachment_dir_for_note(vault, "a.md")
    new_dir = attachment_dir_for_note(vault, "folder/a.md")
    assert not old_dir.exists()
    assert new_dir.is_dir()
    assert (new_dir / "abc123.png").read_bytes() == b"fake-png-bytes"
    assert "![](a.attachments/abc123.png)" in moved.content


def test_move_note_renaming_stem_renames_attachment_dir_and_rewrites_body(
    vault: Path,
) -> None:
    write_note(vault, "idea.md", "![](idea.attachments/abc123.png)")
    attachment_dir = attachment_dir_for_note(vault, "idea.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    moved, _ = move_note(vault, "idea.md", "better-idea.md")

    old_dir = attachment_dir_for_note(vault, "idea.md")
    new_dir = attachment_dir_for_note(vault, "better-idea.md")
    assert not old_dir.exists()
    assert new_dir.is_dir()
    assert (new_dir / "abc123.png").read_bytes() == b"fake-png-bytes"
    assert "better-idea.attachments/abc123.png" in moved.content
    assert "](idea.attachments/abc123.png)" not in moved.content
    # Persisted to disk too, not just the returned in-memory note.
    assert (
        "better-idea.attachments/abc123.png"
        in read_note(vault, "better-idea.md").content
    )


def test_move_note_renaming_stem_does_not_corrupt_unrelated_suffix_match(
    vault: Path,
) -> None:
    """Regression: a blind (non-anchored) substring replace of
    `<old-stem>.attachments/` would also mangle an unrelated reference
    whose own folder name merely *ends with* the old stem -- e.g. renaming
    idea.md must not touch a cross-note reference to
    `other-idea.attachments/...`, since `"idea.attachments/"` is a
    substring of `"other-idea.attachments/"`."""
    write_note(
        vault,
        "idea.md",
        "![](idea.attachments/abc123.png)\nSee also ![](other-idea.attachments/x.png).",
    )
    attachment_dir = attachment_dir_for_note(vault, "idea.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    moved, _ = move_note(vault, "idea.md", "better-idea.md")

    # The note's own reference is rewritten...
    assert "better-idea.attachments/abc123.png" in moved.content
    # ...but the unrelated cross-note reference is untouched.
    assert "other-idea.attachments/x.png" in moved.content
    assert "other-better-idea.attachments" not in moved.content


def test_move_note_without_attachment_dir_does_not_raise_or_create_one(
    vault: Path,
) -> None:
    write_note(vault, "a.md", "content")

    move_note(vault, "a.md", "folder/a.md")

    assert not attachment_dir_for_note(vault, "a.md").exists()
    assert not attachment_dir_for_note(vault, "folder/a.md").exists()


def test_retarget_note_links_rebases_its_own_relative_links(vault: Path) -> None:
    # "folder/a.md" links to "target.md", meaning "folder/target.md".
    write_note(vault, "folder/a.md", "See [T](target.md).")
    write_note(vault, "folder/target.md", "content")

    # Simulate the file already having been moved externally (e.g. `mv`)
    # before retarget_note_links is called.
    (vault / "folder" / "a.md").rename(vault / "a.md")

    moved, _ = retarget_note_links(vault, "folder/a.md", "a.md")

    # Now at the root, the same absolute target needs the full path.
    assert "[T](folder/target.md)" in moved.content
    assert "[T](folder/target.md)" in read_note(vault, "a.md").content


def test_retarget_note_links_retargets_other_notes_incoming_links(
    vault: Path,
) -> None:
    write_note(vault, "linker.md", "See [B](b.md) for details.")
    write_note(vault, "b.md", "content")
    (vault / "folder").mkdir()
    (vault / "b.md").rename(vault / "folder" / "b.md")

    _, retargeted = retarget_note_links(vault, "b.md", "folder/b.md")

    assert retargeted == ["linker.md"]
    linker = read_note(vault, "linker.md")
    assert "[B](folder/b.md)" in linker.content
    assert "for details" in linker.content


def test_retarget_note_links_preserves_link_fragment(vault: Path) -> None:
    write_note(vault, "linker.md", "See [B](b.md#section).")
    write_note(vault, "b.md", "content")
    (vault / "folder").mkdir()
    (vault / "b.md").rename(vault / "folder" / "b.md")

    retarget_note_links(vault, "b.md", "folder/b.md")

    linker = read_note(vault, "linker.md")
    assert "[B](folder/b.md#section)" in linker.content


def test_retarget_note_links_same_directory_needs_no_self_rebase(
    vault: Path,
) -> None:
    write_note(vault, "old-name.md", "See [T](target.md).")
    write_note(vault, "target.md", "content")
    write_note(vault, "linker.md", "See [B](old-name.md).")

    (vault / "old-name.md").rename(vault / "new-name.md")

    moved, retargeted = retarget_note_links(vault, "old-name.md", "new-name.md")

    # Same directory -- the note's own relative link needed no rewrite.
    assert "[T](target.md)" in moved.content
    # But other notes still get retargeted.
    assert retargeted == ["linker.md"]
    assert "[B](new-name.md)" in read_note(vault, "linker.md").content


def test_retarget_note_links_does_not_touch_unrelated_links(vault: Path) -> None:
    write_note(vault, "linker.md", "See [C](c.md).")
    write_note(vault, "b.md", "content")
    write_note(vault, "c.md", "content")
    (vault / "folder").mkdir()
    (vault / "b.md").rename(vault / "folder" / "b.md")

    _, retargeted = retarget_note_links(vault, "b.md", "folder/b.md")

    assert not retargeted
    assert "[C](c.md)" in read_note(vault, "linker.md").content


def test_retarget_note_links_missing_destination_raises(vault: Path) -> None:
    with pytest.raises(NoteNotFoundError):
        retarget_note_links(vault, "old.md", "new.md")


def test_retarget_note_links_skips_unreadable_other_note(vault: Path) -> None:
    write_note(vault, "b.md", "content")
    (vault / "bad.md").write_bytes(b"\xff\xfe not valid utf-8")
    (vault / "folder").mkdir()
    (vault / "b.md").rename(vault / "folder" / "b.md")

    # An unreadable sibling note must not abort the whole operation.
    _, retargeted = retarget_note_links(vault, "b.md", "folder/b.md")

    assert not retargeted


def test_retarget_note_links_write_failure_keeps_already_written_linkers(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a write failure partway through retargeting must not
    discard the `retargeted` entries already earned by linkers processed
    before it -- the caller (the watcher's rename-pairing path) relies on
    that list to know exactly which notes' files actually changed on
    disk, so it can keep their index rows in sync."""
    write_note(vault, "target.md", "content")
    write_note(vault, "linker-a.md", "See [A](target.md).")
    write_note(vault, "linker-b.md", "See [B](target.md).")
    (vault / "target.md").rename(vault / "renamed.md")

    def flaky_write(file: Path, content: bytes) -> None:
        if file.name == "linker-b.md":
            raise OSError("simulated write failure")
        write_whole(file, content)

    monkeypatch.setattr(notes_service_module, "write_whole", flaky_write)

    _, retargeted = retarget_note_links(vault, "target.md", "renamed.md")

    # linker-a.md's write succeeded and is reported; linker-b.md's write
    # failed and is skipped (logged), but does not abort the loop or
    # discard linker-a.md's already-earned entry.
    assert retargeted == ["linker-a.md"]
    assert "[A](renamed.md)" in read_note(vault, "linker-a.md").content
    assert "[B](target.md)" in read_note(vault, "linker-b.md").content


def test_retarget_note_links_relocates_attachment_dir_when_stem_unchanged(
    vault: Path,
) -> None:
    write_note(vault, "a.md", "![](a.attachments/abc123.png)")
    attachment_dir = attachment_dir_for_note(vault, "a.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    (vault / "folder").mkdir()
    (vault / "a.md").rename(vault / "folder" / "a.md")

    moved, _ = retarget_note_links(vault, "a.md", "folder/a.md")

    old_dir = attachment_dir_for_note(vault, "a.md")
    new_dir = attachment_dir_for_note(vault, "folder/a.md")
    assert not old_dir.exists()
    assert new_dir.is_dir()
    assert (new_dir / "abc123.png").read_bytes() == b"fake-png-bytes"
    # Same stem -- no body-reference rewrite needed.
    assert "![](a.attachments/abc123.png)" in moved.content


def test_retarget_note_links_renaming_stem_relocates_dir_and_rewrites_body(
    vault: Path,
) -> None:
    write_note(vault, "idea.md", "![](idea.attachments/abc123.png)")
    attachment_dir = attachment_dir_for_note(vault, "idea.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    (vault / "idea.md").rename(vault / "better-idea.md")

    moved, _ = retarget_note_links(vault, "idea.md", "better-idea.md")

    old_dir = attachment_dir_for_note(vault, "idea.md")
    new_dir = attachment_dir_for_note(vault, "better-idea.md")
    assert not old_dir.exists()
    assert new_dir.is_dir()
    assert (new_dir / "abc123.png").read_bytes() == b"fake-png-bytes"
    assert "better-idea.attachments/abc123.png" in moved.content
    assert "](idea.attachments/abc123.png)" not in moved.content
    assert (
        "better-idea.attachments/abc123.png"
        in read_note(vault, "better-idea.md").content
    )


def test_retarget_note_links_without_attachment_dir_does_not_raise_or_create_one(
    vault: Path,
) -> None:
    write_note(vault, "old.md", "content")
    (vault / "old.md").rename(vault / "new.md")

    retarget_note_links(vault, "old.md", "new.md")

    assert not attachment_dir_for_note(vault, "old.md").exists()
    assert not attachment_dir_for_note(vault, "new.md").exists()


def test_retarget_note_links_unrelated_notes_attachment_dir_untouched(
    vault: Path,
) -> None:
    write_note(vault, "other.md", "![](other.attachments/x.png)")
    other_dir = attachment_dir_for_note(vault, "other.md")
    other_dir.mkdir(parents=True)
    (other_dir / "x.png").write_bytes(b"x")

    write_note(vault, "idea.md", "content")
    (vault / "idea.md").rename(vault / "renamed.md")

    retarget_note_links(vault, "idea.md", "renamed.md")

    assert other_dir.is_dir()
    assert "![](other.attachments/x.png)" in read_note(vault, "other.md").content


def test_retarget_note_links_attachment_move_failure_leaves_refs_pointing_at_old_stem(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: if move_attachment_dir fails, the note's own body must
    NOT be rewritten to point at the new stem -- the folder never actually
    moved, so rewriting the reference would point a working embed at a
    location that doesn't exist. attachment_moved must gate the rewrite
    separately from had_attachment_dir (which only reflects "was there
    something to move")."""
    write_note(vault, "idea.md", "![](idea.attachments/abc123.png)")
    attachment_dir = attachment_dir_for_note(vault, "idea.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")
    (vault / "idea.md").rename(vault / "better-idea.md")

    def boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("simulated attachment-move failure")

    monkeypatch.setattr(notes_service_module, "move_attachment_dir", boom)

    moved, _ = retarget_note_links(vault, "idea.md", "better-idea.md")

    # Link-repointing still completed (no attachment/link coupling)...
    # ...but the attachment reference was NOT rewritten, since the
    # folder never actually moved.
    assert "idea.attachments/abc123.png" in moved.content
    assert "better-idea.attachments" not in moved.content
    # The folder itself is still at its old location, untouched.
    assert attachment_dir.is_dir()
    assert (attachment_dir / "abc123.png").read_bytes() == b"fake-png-bytes"
    assert "![](idea.attachments/abc123.png)" in moved.content


def test_delete_note_removes_attachment_dir(vault: Path) -> None:
    write_note(vault, "a.md", "content")
    attachment_dir = attachment_dir_for_note(vault, "a.md")
    attachment_dir.mkdir(parents=True)
    (attachment_dir / "abc123.png").write_bytes(b"fake-png-bytes")

    delete_note(vault, "a.md")

    assert not attachment_dir.exists()


def test_delete_note_without_attachment_dir_does_not_raise(vault: Path) -> None:
    write_note(vault, "a.md", "content")

    delete_note(vault, "a.md")

    assert not attachment_dir_for_note(vault, "a.md").exists()


def test_rename_rewrites_wikilinks_keeping_their_parts(vault: Path) -> None:
    write_note(vault, "linker.md", "[[Old]] [[Old|x]] ![[Old#H]] [[old.md]] `[[Old]]`")
    write_note(vault, "Old.md", "content")

    _, retargeted = move_note(vault, "Old.md", "New.md")

    assert retargeted == ["linker.md"]
    assert (
        "[[New]] [[New|x]] ![[New#H]] [[New.md]] `[[Old]]`"
        in read_note(vault, "linker.md").content
    )


def test_move_that_keeps_a_wikilink_resolving_leaves_the_file_alone(
    vault: Path,
) -> None:
    write_note(vault, "linker.md", "See [[Note]].")
    write_note(vault, "a/Note.md", "content")
    before = (vault / "linker.md").read_bytes()

    _, retargeted = move_note(vault, "a/Note.md", "b/Note.md")

    assert not retargeted
    assert (vault / "linker.md").read_bytes() == before


def test_rename_into_a_shared_name_uses_the_shortest_unique_path(
    vault: Path,
) -> None:
    write_note(vault, "linker.md", "See [[Old]].")
    write_note(vault, "a/Old.md", "content")
    write_note(vault, "b/Note.md", "other")

    move_note(vault, "a/Old.md", "a/Note.md")

    assert "See [[a/Note]]." in read_note(vault, "linker.md").content


def test_wikilink_to_a_different_same_named_note_is_untouched(vault: Path) -> None:
    write_note(vault, "x/linker.md", "See [[Note]].")
    write_note(vault, "x/Note.md", "mine")
    write_note(vault, "a/Note.md", "moving")

    _, retargeted = move_note(vault, "a/Note.md", "b/Note.md")

    assert not retargeted
    assert "See [[Note]]." in read_note(vault, "x/linker.md").content


def test_move_does_not_capture_links_to_another_same_named_note(
    vault: Path,
) -> None:
    # `[[Note]]` resolves to `mid/Note.md` (the shortest path). Moving
    # the deeper note to the vault root would make it win instead, so the
    # link is pinned to the note it meant.
    write_note(vault, "linker.md", "See [[Note]].")
    write_note(vault, "mid/Note.md", "meant")
    write_note(vault, "deep/er/Note.md", "moving")

    _, retargeted = move_note(vault, "deep/er/Note.md", "Note.md")

    assert retargeted == ["linker.md"]
    assert "See [[mid/Note]]." in read_note(vault, "linker.md").content


def test_move_rewrites_the_moved_notes_own_wikilinks_when_needed(
    vault: Path,
) -> None:
    write_note(vault, "a/X.md", "Uses [[Y]] and [[Z]].")
    write_note(vault, "a/Y.md", "same folder as X")
    write_note(vault, "b/Y.md", "where X is going")
    write_note(vault, "Z.md", "unique")

    note, _ = move_note(vault, "a/X.md", "b/X.md")

    assert "Uses [[a/Y]] and [[Z]]." in note.content


def test_links_to_a_deleted_note_work_again_once_it_is_restored(vault: Path) -> None:
    write_note(vault, "Other.md", "See [[Note]] and [the note](Note.md).")
    write_note(vault, "Note.md", "root")
    write_note(vault, "sub/Note.md", "sub")
    before = (vault / "Other.md").read_bytes()

    trashed = discard_note(vault, "Note.md", retention_days=30)
    assert trashed is not None
    restore_note(vault, trashed)

    assert (vault / "Other.md").read_bytes() == before


def test_rewrite_never_writes_a_target_a_wikilink_cannot_hold(vault: Path) -> None:
    write_note(vault, "Index.md", "See [[A/Spec]].")
    write_note(vault, "A/Spec.md", "moving")
    write_note(vault, "A/B/Spec.md", "other")

    move_note(vault, "A/Spec.md", "C#/Spec.md")

    assert "See [[A/Spec]]." in read_note(vault, "Index.md").content


def _disk_version(vault: Path, path: str) -> str:
    return hashlib.sha256((vault / path).read_bytes()).hexdigest()


def test_read_note_version_is_the_sha256_of_the_raw_file(vault: Path) -> None:
    (vault / "note.md").write_bytes(b"---\ntitle: A\n---\nBody.\n")

    note = read_note(vault, "note.md")

    assert note.version == _disk_version(vault, "note.md")


def test_read_note_version_hashes_crlf_and_lone_cr_bytes_as_they_are(
    vault: Path,
) -> None:
    # The content still reads with universal newlines, as before; only the
    # version sees the bytes exactly as they sit on disk.
    (vault / "note.md").write_bytes(b"line one\r\nline two\rline three\n")

    note = read_note(vault, "note.md")

    assert note.content == "line one\nline two\nline three\n"
    assert note.version == _disk_version(vault, "note.md")
    assert note.version != hashlib.sha256(note.content.encode()).hexdigest()


def test_read_note_version_changes_when_the_file_changes(vault: Path) -> None:
    (vault / "note.md").write_text("first", encoding="utf-8")
    before = read_note(vault, "note.md").version

    (vault / "note.md").write_text("second", encoding="utf-8")

    assert read_note(vault, "note.md").version != before


def test_every_returned_note_carries_the_version_of_its_file(vault: Path) -> None:
    written = write_note(vault, "a.md", "See [B](b.md).")
    assert written.version == _disk_version(vault, "a.md")
    write_note(vault, "b.md", "bravo")

    modified = modify_note(vault, "a.md", lambda raw: raw + "\nMore.\n")
    assert modified.version == _disk_version(vault, "a.md")

    moved, _ = move_note(vault, "a.md", "folder/a.md")
    assert moved.version == _disk_version(vault, "folder/a.md")

    retitled, _ = move_note(vault, "folder/a.md", "folder/a.md", title="Renamed")
    assert retitled.version == _disk_version(vault, "folder/a.md")

    (vault / "folder" / "a.md").rename(vault / "a.md")
    retargeted, _ = retarget_note_links(vault, "folder/a.md", "a.md")
    assert retargeted.version == _disk_version(vault, "a.md")


def test_write_note_with_the_current_version_saves(vault: Path) -> None:
    loaded = write_note(vault, "note.md", "first")

    saved = write_note(vault, "note.md", "second", expected_version=loaded.version)

    assert "second" in read_note(vault, "note.md").content
    assert saved.version != loaded.version
    assert saved.version == _disk_version(vault, "note.md")


def test_write_note_with_a_stale_version_raises_and_leaves_the_file(
    vault: Path,
) -> None:
    loaded = write_note(vault, "note.md", "first")
    write_note(vault, "note.md", "changed elsewhere")
    on_disk = (vault / "note.md").read_bytes()

    with pytest.raises(NoteVersionConflictError):
        write_note(vault, "note.md", "mine", expected_version=loaded.version)

    assert (vault / "note.md").read_bytes() == on_disk


def test_write_note_with_a_version_for_a_missing_note_raises_without_creating(
    vault: Path,
) -> None:
    loaded = write_note(vault, "note.md", "first")
    delete_note(vault, "note.md")

    with pytest.raises(NoteVersionConflictError):
        write_note(vault, "note.md", "mine", expected_version=loaded.version)

    assert not (vault / "note.md").exists()


@pytest.mark.parametrize("how", ["write", "modify", "relink"])
def test_a_file_with_a_byte_order_mark_keeps_one_frontmatter_block(
    vault: Path, how: str
) -> None:
    file_path = vault / "marked.md"
    file_path.write_bytes(
        b"\xef\xbb\xbf---\r\ntitle: Marked\r\n---\r\n\r\n[x](old.md)\r\n"
    )

    before = read_note(vault, "marked.md")
    assert before.title == "Marked"
    assert before.content.startswith("---\n")
    if how == "write":
        write_note(vault, "marked.md", f"\ufeff{before.content}")
    elif how == "modify":
        modify_note(vault, "marked.md", lambda text: f"{text}more\n")
    else:
        (vault / "old.md").write_text("# Old\n", encoding="utf-8")
        move_note(vault, "old.md", "new.md")

    saved = file_path.read_bytes()
    assert saved.startswith(b"\xef\xbb\xbf---\r\ntitle: Marked\r\n")
    assert saved.count(b"---\r\n") == 2
    assert saved.count(b"\n") == saved.count(b"\r\n")


def test_text_without_created_keeps_the_date_of_the_note_it_replaces(
    vault: Path,
) -> None:
    (vault / "a.md").write_text(
        "---\ncreated: '2020-01-02T03:04:05+00:00'\n---\n\nOld\n", encoding="utf-8"
    )

    note = write_note(vault, "a.md", "New text\n")

    assert note.created == datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert "created: '2020-01-02T03:04:05+00:00'" in note.content


@pytest.mark.parametrize(
    "block",
    [
        "---\ntitle: a: b\n---\n",
        "---\ndue: 2026-02-30\n---\n",
        "---\n2024: x\n---\n",
        "---\ncontent: x\n---\n",
        '{\n"title": \n}\n',
    ],
)
def test_a_note_whose_frontmatter_is_broken_can_still_be_replaced(
    vault: Path, block: str
) -> None:
    (vault / "a.md").write_text(f"{block}\nOld\n", encoding="utf-8")

    assert write_note(vault, "a.md", "New text\n").created is not None


def test_a_line_edit_hides_a_byte_order_mark_and_keeps_it(vault: Path) -> None:
    file_path = vault / "a.md"
    file_path.write_bytes(b"\xef\xbb\xbf- [ ] Do it\r\n")
    seen: list[str] = []

    def tick(text: str) -> str:
        seen.append(text)
        return text.replace("[ ]", "[x]")

    edit_note_text(vault, "a.md", tick)

    assert seen == ["- [ ] Do it\r\n"]
    assert file_path.read_bytes() == b"\xef\xbb\xbf- [x] Do it\r\n"
