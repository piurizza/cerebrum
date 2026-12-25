"""The trash: a deleted note waits in `.trash/<UTC time>/<its path>` until it
is restored, purged, or older than the retention.

The time is in the path, so the trash needs no database. A note goes in and
comes out by a plain rename: its bytes stay as they were, its links are not
rewritten, and other notes' links to it work again once it is back. That is why
none of this goes through `move_note`, which parses and relinks.

`.trash/` is not Cerebrum's alone: an editor may put its own deleted files
there. Only folders whose name is exactly a time (`_time_of`) are ours.
"""

from __future__ import annotations

import errno
import filecmp
import logging
import os
import posixpath
import re
import shutil
import uuid
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cerebrum.attachments.service import attachment_dir_for_note
from cerebrum.history import recorder as history
from cerebrum.notes.models import TrashedNote, TrashedNotes
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    delete_note,
    locked_paths,
    note_version,
    resolve_note_path,
)
from cerebrum.read_only import ensure_vault_writable
from cerebrum.symlinks import resolve_links

logger = logging.getLogger(__name__)

TRASH = ".trash"
_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
_TIME_FOLDER = re.compile(r"(\d{8}T\d{6}Z)(-[1-9]\d*)?", re.ASCII)


def _now() -> datetime:
    # Its own function so tests can stand in a fixed moment.
    return datetime.now(UTC)


def _time_of(folder: str) -> datetime | None:
    """When the notes in the trash folder named `folder` were deleted, None
    for a folder that isn't one of ours. The suffix tells apart notes deleted
    within one second."""
    match = _TIME_FOLDER.fullmatch(folder)
    if match is None:
        return None
    try:
        return datetime.strptime(match[1], _TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def in_trash(vault_root: Path, path: str) -> bool:
    """Whether `path` names something in the trash, however it is spelled and
    also through a link. Case is ignored, as macOS and Windows do."""
    vault = vault_root.resolve()
    if "\0" in path:
        return False
    spelled = posixpath.normpath(path)
    target = resolve_links(vault / path)
    resolved = os.path.relpath(target, vault) if target else spelled
    return any(
        Path(p).parts[:1] and Path(p).parts[0].casefold() == TRASH
        for p in (spelled, resolved)
    )


def original_path(path: str) -> str | None:
    """The path a trashed note was deleted from, None for any other path."""
    parts = posixpath.normpath(path).split("/", 2)
    if len(parts) < 3 or parts[0] != TRASH or _time_of(parts[1]) is None:
        return None
    return parts[2]


def discard_note(
    vault_root: Path,
    path: str,
    *,
    retention_days: int,
    expected_version: str | None = None,
) -> str | None:
    """Delete a note: move it and its attachments to the trash and return its
    path there. With a retention of 0 there is no trash: the note is deleted
    for good and None returned.

    `expected_version` is checked as in `delete_note`. A note already in the
    trash is refused, since only a purge deletes it."""
    given = posixpath.normpath(path)
    if given.startswith(("/", "../")):
        # It may lead back into the vault, but under `.trash/` it would lead
        # out of the note's own folder, onto other notes.
        raise InvalidNotePathError(path)
    if in_trash(vault_root, path):
        raise InvalidNotePathError(
            path,
            "The note is in .trash/ already; move it out first, then delete it"
            if original_path(path) is None
            else "The note is in the trash already; only purging it deletes it",
        )
    if retention_days == 0:
        delete_note(vault_root, path, expected_version=expected_version)
        return None
    ensure_vault_writable(vault_root)
    source = resolve_note_path(vault_root, path)
    with locked_paths(source):
        if not source.is_file():
            raise NoteNotFoundError(path)
        if (
            expected_version is not None
            and note_version(source.read_bytes()) != expected_version
        ):
            raise NoteVersionConflictError(path)
        # A folder of its own for each delete: nothing can be in its way.
        folder = _new_time_folder(vault_root, path)
        trashed = f"{TRASH}/{folder.name}/{given}"
        try:
            _move_with_attachments(vault_root, (source, given), trashed)
        except BaseException:
            _remove_empty_folders(vault_root, trashed)
            raise
    return trashed


def restore_note(vault_root: Path, path: str) -> str:
    """Put a trashed note back where it was deleted from, with its
    attachments, and return that path. Refused when a note is there now."""
    ensure_vault_writable(vault_root)
    source, back = _resolve_trashed(vault_root, path)
    destination = resolve_note_path(vault_root, back)
    # The file locks: a rename replaces a file without a word, so a note created
    # at the original path in the same instant would be lost. The time folder's:
    # the purge would remove the attachments that are still in it.
    with locked_paths(source, destination, _time_folder(source, path)):
        if not source.is_file():
            raise NoteNotFoundError(path)
        if destination.exists():
            raise NoteAlreadyExistsError(back)
        _move_with_attachments(vault_root, (source, path), back)
        _remove_empty_folders(vault_root, path)
    return back


def purge_note(vault_root: Path, path: str) -> None:
    """Delete one note in the trash for good, now."""
    source, _ = _resolve_trashed(vault_root, path)
    with locked_paths(_time_folder(source, path)):
        delete_note(vault_root, path)
        _remove_empty_folders(vault_root, path)


def list_trash(vault_root: Path, limit: int, *, retention_days: int) -> TrashedNotes:
    """The deleted notes, the last deleted first."""
    notes = [
        TrashedNote(
            path=f"{TRASH}/{folder.name}/{original}",
            original_path=original,
            deleted_at=deleted_at,
        )
        for folder, deleted_at in _time_folders(vault_root)
        for original in _notes_in(folder)
    ]
    notes.sort(key=lambda note: note.path)
    notes.sort(key=lambda note: note.deleted_at, reverse=True)
    return TrashedNotes(
        total=len(notes), notes=notes[:limit], retention_days=retention_days
    )


def purge_expired(vault_root: Path, retention_days: int) -> int:
    """Remove the trash folders older than `retention_days` and return how
    many. With 0, which turns the trash off, the notes already in it stay:
    changing a setting must not delete them all at once."""
    if retention_days == 0:
        return 0
    ensure_vault_writable(vault_root)
    cutoff = _now() - timedelta(days=retention_days)
    removed = 0
    for folder, deleted_at in _time_folders(vault_root):
        if deleted_at >= cutoff:
            continue
        # Not while a restore is moving a note out of it.
        with locked_paths(folder):
            try:
                # Links inside are removed, never followed.
                shutil.rmtree(folder)
            except FileNotFoundError:
                continue  # its last note was restored in the meantime
            except OSError:
                # The others still have to go.
                logger.warning("could not remove %s", folder, exc_info=True)
                continue
        removed += 1
    return removed


def restores_to(path: str, new_path: str) -> bool:
    """Whether a move of `path` is a restore, which only `restore_note` does:
    a move rewrites the note's own links, and would point them into the trash.
    Refuses any place but the one the note was deleted from."""
    original = original_path(path)
    if original is None:
        return False
    if posixpath.normpath(new_path) != original:
        raise InvalidNotePathError(
            new_path,
            f"A deleted note can only go back to '{original}'; move it from there",
        )
    return True


def _resolve_trashed(vault_root: Path, path: str) -> tuple[Path, str]:
    """A trashed note's file and the path it was deleted from."""
    original = original_path(path)
    if original is None:
        raise InvalidNotePathError(
            path, "Not a deleted note: its path is .trash/<time>/<original path>"
        )
    file_path = resolve_note_path(vault_root, path)
    if file_path != vault_root.resolve() / posixpath.normpath(path):
        raise InvalidNotePathError(path, "A link in the trash is not a deleted note")
    return file_path, original


def _time_folder(file_path: Path, path: str) -> Path:
    """The time folder that the trashed note `path`, at `file_path`, is in."""
    return file_path.parents[len(Path(posixpath.normpath(path)).parts) - 3]


def _new_time_folder(vault_root: Path, path: str) -> Path:
    """Create an empty trash folder named after this moment."""
    vault = vault_root.resolve()
    trash = vault / TRASH
    with suppress(FileExistsError):
        trash.mkdir()
    if not _is_plain_folder(trash):
        raise InvalidNotePathError(
            path, ".trash must be a folder, and not a link, to delete a note"
        )
    name = _now().strftime(_TIME_FORMAT)
    attempt = 1
    while True:
        folder = trash / (name if attempt == 1 else f"{name}-{attempt}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            attempt += 1


def _is_plain_folder(folder: Path) -> bool:
    return folder.is_dir() and not folder.is_symlink()


def _move_with_attachments(
    vault_root: Path, source: tuple[Path, str], new_path: str
) -> None:
    """Rename a note's file and its attachments folder, all or nothing.
    `source` is the file and its path in the vault."""
    file_path, path = source
    attachments = attachment_dir_for_note(vault_root, path)
    moves = [
        (file_path, resolve_note_path(vault_root, new_path)),
        *_attachment_moves(attachments, attachment_dir_for_note(vault_root, new_path)),
    ]
    done: list[tuple[Path, Path]] = []
    try:
        for old, new in moves:
            try:
                new.parent.mkdir(parents=True, exist_ok=True)
            except (FileExistsError, NotADirectoryError) as exc:
                raise InvalidNotePathError(
                    new_path, "A file has the name of one of the note's folders now"
                ) from exc
            if os.path.lexists(new):
                raise FileExistsError(errno.EEXIST, "in the way", str(new))
            _rename(old, new)
            done.append((old, new))
    except BaseException:
        for origin, moved in reversed(done):
            origin.parent.mkdir(parents=True, exist_ok=True)
            _rename(moved, origin)
        raise
    history.moved(*moves[0])
    # What is left has the same bytes at the destination.
    if _is_plain_folder(attachments):
        _remove(attachments)


def _attachment_moves(old: Path, new: Path) -> list[tuple[Path, Path]]:
    """The renames that bring the attachments folder `old` to `new`: one, or
    where a folder is there already one for each file that it lacks. Refused,
    before anything has moved, when it has another file of the same name."""
    if not os.path.lexists(old):
        return []
    if not os.path.lexists(new):
        return [(old, new)]
    moves = []
    files = (
        [
            Path(directory) / name
            for directory, folders, names in os.walk(old)
            for name in (*names, *folders)
            if name in names or (Path(directory) / name).is_symlink()
        ]
        if _is_plain_folder(old)
        else [old]
    )
    for file in files:
        target = new / file.relative_to(old)
        if not os.path.lexists(target):
            moves.append((file, target))
        elif not _same_file(file, target):
            raise InvalidNotePathError(
                new.name,
                f"{new.name} has another file named {target.name} now; "
                "move it away first",
            )
    return moves


def _same_file(one: Path, other: Path) -> bool:
    if one.is_symlink() or other.is_symlink():
        return (
            one.is_symlink()
            and other.is_symlink()
            and one.readlink() == (other.readlink())
        )
    return one.is_file() and other.is_file() and filecmp.cmp(one, other, shallow=False)


def _rename(old: Path, new: Path) -> None:
    """Rename a file or a folder, also to another disk, which a folder of the
    vault can be. There it is copied beside its new place first, so that a copy
    cut short is never taken for the note."""
    try:
        old.rename(new)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    copy = new.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        if _is_plain_folder(old):
            shutil.copytree(old, copy, symlinks=True)
        else:
            shutil.copy2(old, copy, follow_symlinks=False)
        copy.rename(new)
    except BaseException:
        _remove(copy)
        raise
    # The copy is complete: from here on the move has happened.
    _remove(old)


def _remove(path: Path) -> None:
    try:
        if _is_plain_folder(path):
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        logger.warning("could not remove %s", path, exc_info=True)


def _remove_empty_folders(vault_root: Path, trashed: str) -> None:
    """Remove the folders of `trashed` that are empty now, its time folder
    included."""
    trash = vault_root.resolve() / TRASH
    folder = (vault_root.resolve() / posixpath.normpath(trashed)).parent
    with suppress(OSError):  # not empty, or gone already
        while folder != trash and folder.is_relative_to(trash):
            folder.rmdir()
            folder = folder.parent


def _time_folders(vault_root: Path) -> Iterator[tuple[Path, datetime]]:
    vault = vault_root.resolve()
    trash = vault / TRASH
    if not _is_plain_folder(trash):
        return
    try:
        entries = sorted(trash.iterdir())
    except OSError:
        return
    for entry in entries:
        deleted_at = _time_of(entry.name)
        if deleted_at is not None and _is_plain_folder(entry):
            yield entry, deleted_at


def _notes_in(folder: Path) -> list[str]:
    return [
        (Path(directory) / name).relative_to(folder).as_posix()
        for directory, _, names in os.walk(folder)
        for name in names
        if name.endswith(".md") and not (Path(directory) / name).is_symlink()
    ]
