"""Moving a folder with everything in it."""

from __future__ import annotations

import logging
import os
import posixpath
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path

from cerebrum.notes.file_lock import file_lock
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteNotFoundError,
    NotesToRead,
    NoteTheMove,
    iter_note_paths,
    move_note,
    resolve_written_note_path,
    retarget_note_links,
)
from cerebrum.notes.wikilinks import is_hidden_path, is_utf_8

logger = logging.getLogger(__name__)


class FolderExistsError(Exception):
    """There is something at the new path already."""


class NoteInTheWayError(Exception):
    """A note of the folder can't move, as another one is at its new path."""


class FolderNotFoundError(Exception):
    """No note is in a folder of this path."""


def check_folder_move(
    vault_root: Path, folder: str, new_folder: str, *, into_existing: bool = False
) -> list[str]:
    """The notes in `folder`, when it can become `new_folder`, or a part of it
    with `into_existing`. Raises InvalidNotePathError, FolderNotFoundError,
    FolderExistsError or NoteInTheWayError otherwise.
    Both paths are as `posixpath.normpath` gives them."""
    for path in (folder, new_folder):
        if path == "." or path.startswith(("/", "../")) or path == "..":
            raise InvalidNotePathError(path, "A folder needs a name")
    if new_folder == folder or new_folder.startswith(f"{folder}/"):
        raise InvalidNotePathError(new_folder, "A folder can't be moved into itself")
    if new_folder.endswith(".attachments"):
        raise InvalidNotePathError(
            new_folder, "A folder ending in .attachments is for the files of a note"
        )
    old, new = vault_root / folder, vault_root / new_folder
    if old.resolve() != vault_root.resolve() / folder:
        raise InvalidNotePathError(
            folder, "This folder is a link to another one, or in such a link"
        )
    # `iter_note_paths` leaves these out, so they would stay behind unmentioned.
    for file in old.rglob("*.md"):
        path = file.relative_to(vault_root).as_posix()
        if not is_utf_8(path) and not is_hidden_path(path):
            raise InvalidNotePathError(
                folder, "A name in this folder isn't UTF-8. Rename it on disk first"
            )
    notes = [
        path for path in iter_note_paths(vault_root) if path.startswith(f"{folder}/")
    ]
    if not notes:
        raise FolderNotFoundError(folder)
    # Not `new.exists()`: Python 3.12 raises for a name that is too long.
    if os.path.exists(new) and new.samefile(old):
        raise InvalidNotePathError(
            new_folder,
            "This disk doesn't tell capitals from small letters. Give the folder"
            " another name first, and then this one",
        )
    if os.path.lexists(new) and not (into_existing and new.is_dir()):
        raise FolderExistsError(new_folder)
    # Every name is checked before the first note moves.
    for note in notes:
        there = moved_path(note, folder, new_folder)
        resolve_written_note_path(vault_root, there)
        if os.path.lexists(vault_root / there):
            raise NoteInTheWayError(there)
    return notes


def moved_path(path: str, folder: str, new_folder: str) -> str:
    return f"{new_folder}{path[len(folder) :]}"


def move_folder(
    vault_root: Path,
    move: tuple[str, str],
    notes: list[str],
    notes_to_read: NotesToRead,
    note_the_move: NoteTheMove = lambda _old, _new: nullcontext(),
) -> Iterator[tuple[str, list[str] | None]]:
    """Move `notes` one after another, each as `move_note` does, so that every
    link keeps reaching its note, and then what else is in the folder. Gives
    each note with the other notes whose links changed, or with None when it
    stays where it was, for example because it can't be parsed. A note that is a
    link moves as one, and the watcher sees to the rest."""
    folder, new_folder = move
    for path in notes:
        if (vault_root / path).is_symlink():
            continue
        try:
            _, relinked = move_note(
                vault_root,
                path,
                moved_path(path, folder, new_folder),
                notes_to_read=notes_to_read,
                note_the_move=note_the_move,
            )
        except NoteNotFoundError:
            continue  # deleted or moved meanwhile
        except Exception:  # noqa: BLE001 -- one bad note must not stop the others
            logger.exception("Can't move %s to %s", path, new_folder)
            yield path, _links_after_all(vault_root, path, move, notes_to_read)
            continue
        yield path, relinked
    _move_the_rest(vault_root / folder, vault_root / new_folder)


def _links_after_all(
    vault_root: Path, path: str, move: tuple[str, str], notes_to_read: NotesToRead
) -> list[str] | None:
    """For a note whose move failed: None when it is where it was. When only its
    links couldn't be written, they get another try."""
    new_path = moved_path(path, *move)
    if (vault_root / path).exists() or not (vault_root / new_path).exists():
        return None
    try:
        return retarget_note_links(vault_root, path, new_path, None, notes_to_read)[1]
    except Exception:  # noqa: BLE001 -- the note has moved all the same
        logger.exception("%s is moved, but its links couldn't be rewritten", new_path)
        return []


def _move_the_rest(folder: Path, new_folder: Path) -> None:
    """The files that are no notes, and the folders. A note still there stays,
    with its files, and nothing at the new place is replaced."""
    for above, _, files in os.walk(folder, topdown=False):
        here = Path(above)
        note = _note_of(folder, here)
        # Someone may be moving that note elsewhere: its files, which go after it,
        # are not to be taken in between.
        with file_lock(note.resolve()) if note else nullcontext():
            if (note is None or not note.exists()) and here.exists():
                _move_files(here, files, (folder, new_folder))


def _note_of(folder: Path, here: Path) -> Path | None:
    """The note whose files are in `here`, if that is, or is in, an attachments
    folder: one in `folder`, or `folder` itself."""
    for above in (here, *here.parents):
        if above.name.endswith(".attachments"):
            return above.with_name(f"{above.name.removesuffix('.attachments')}.md")
        if above == folder:
            break
    return None


def _move_files(here: Path, files: list[str], move: tuple[Path, Path]) -> None:
    folder, new_folder = move
    there = new_folder / here.relative_to(folder)
    try:
        for name in os.listdir(here):
            item = here / name
            is_note = name in files and name.endswith(".md")
            if item.is_symlink():
                _move_link(item, there / name, move)
            elif name in files and (not is_note or name.startswith(".")):
                _move_file(item, there / name)
        if not os.listdir(here):
            here.rmdir()
    except OSError:
        logger.exception("Can't move what else is in %s", here)


def _move_file(item: Path, there: Path) -> None:
    if not os.path.lexists(there):
        there.parent.mkdir(parents=True, exist_ok=True)
        item.rename(there)


def _move_link(item: Path, there: Path, move: tuple[Path, Path]) -> None:
    """Moves a link so that it leads where it did, or to where that went."""
    if os.path.lexists(there):
        return
    leads_to = os.readlink(item)
    if not os.path.isabs(leads_to):
        folder, new_folder = move
        target = Path(os.path.normpath(item.parent / leads_to))
        if target.is_relative_to(folder):
            target = new_folder / target.relative_to(folder)
        leads_to = os.path.relpath(target, there.parent)
    there.parent.mkdir(parents=True, exist_ok=True)
    there.symlink_to(leads_to)
    item.unlink()


def clean_folder(path: str) -> str:
    return posixpath.normpath(path.strip("/") or ".")
