from __future__ import annotations

import errno
import hashlib
import logging
import os
import posixpath
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import (
    AbstractContextManager,
    ExitStack,
    contextmanager,
    nullcontext,
    suppress,
)
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from cerebrum.attachments.service import (
    attachment_dir_for_note,
    delete_attachment_dir,
    file_in_the_way,
    move_attachment_dir,
)
from cerebrum.history import recorder as history
from cerebrum.notes.file_lock import file_lock
from cerebrum.notes.frontmatter_edit import Scalar
from cerebrum.notes.models import Note, ParsedNote
from cerebrum.notes.parser import (
    BYTE_ORDER_MARK,
    InvalidNoteContentError,
    format_link_target,
    parse_note,
    rebase_links,
    render_note,
    retarget_links,
    retarget_wikilinks,
    with_properties,
)
from cerebrum.notes.wikilinks import NoteMove, is_hidden_path
from cerebrum.read_only import ensure_vault_writable
from cerebrum.symlinks import resolve_links
from cerebrum.whole_files import write_whole

logger = logging.getLogger(__name__)

# Which notes a move has to read to repoint links: given the vault root, the
# old and the new path, every note's path on disk, and the batch's other moves
# as in `NoteMove`, those that may need it. The index knows
# (`index/relinking.py`), and this module stays free of it.
NotesToRead = Callable[
    [Path, tuple[str, str], Sequence[str], Mapping[str, str]], Sequence[str]
]

# What to do around the rename of a note, given its old and new path: tell whoever
# watches the folder that it is ours (`index/own_moves.py`). What it gives, if
# anything, is called once every link to the note is rewritten.
NoteTheMove = Callable[[str, str], AbstractContextManager[Callable[[], None] | None]]

# Said of a file the server may not open: not its path, which is the server's.
NO_PERMISSION = "the server has no permission to read it"


class NoteNotFoundError(Exception):
    pass


class InvalidNotePathError(Exception):
    """A path no note can have. `reason` says why, as a sentence for the
    caller, where there is more to say than that."""

    def __init__(self, path: str, reason: str | None = None) -> None:
        super().__init__(path)
        self.reason = reason


class NoteAlreadyExistsError(Exception):
    pass


class NoteVersionConflictError(Exception):
    """The note on disk is no longer the version the caller loaded:
    it was changed or deleted since."""


def _refuse_too_long(file: Path, path: str) -> None:
    """The file system says how long a name can be: 255 bytes on Linux, 255
    letters on macOS and Windows, some of which take three bytes."""
    try:
        file.lstat()
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise InvalidNotePathError(path, "The path is too long") from exc


def resolve_note_path(vault_root: Path, path: str) -> Path:
    """Resolve a vault-relative note path to an absolute filesystem path.

    Rejects any path that escapes the vault root (e.g. via `..`), that
    doesn't end in `.md`, or that is in `.cerebrum/`, which holds the
    server's own files. Enough for reading, deleting and moving a note
    away; a path about to be written goes through
    `resolve_written_note_path`.
    """
    if "\0" in path:
        raise InvalidNotePathError(path)
    vault_resolved = vault_root.resolve()
    candidate = resolve_links(vault_resolved / path)
    if candidate is None or (
        candidate != vault_resolved and vault_resolved not in candidate.parents
    ):
        raise InvalidNotePathError(path)
    if candidate.suffix != ".md":
        raise InvalidNotePathError(path)
    if _in_server_folder(vault_resolved, candidate):
        raise InvalidNotePathError(
            path, ".cerebrum/ holds the server's own files; no note can be there"
        )
    _refuse_too_long(candidate, path)
    if candidate.is_dir():
        raise InvalidNotePathError(path, "There is a folder with this name")
    return candidate


def _in_server_folder(vault_resolved: Path, resolved: Path) -> bool:
    """Whether a resolved path is in the vault's own `.cerebrum/`, ignoring
    case, as the file systems of macOS and Windows do."""
    top = resolved.relative_to(vault_resolved).as_posix().split("/")[0]
    return top.casefold() == ".cerebrum"


def resolve_written_note_path(
    vault_root: Path, path: str, *, attaching: bool = False
) -> Path:
    """`resolve_note_path` for a note about to be written, or given
    attachments. A hidden path is refused: the note would be saved and then
    appear in no list and no search. That includes `.trash/`: a note gets
    there by a delete (`notes/trash.py`), which a restore undoes exactly.

    A new path can't hold a backslash or a control character either: a
    program on Windows wrote a folder separator, or nobody meant to type it.
    A file that already has such a name can still be edited."""
    candidate = resolve_note_path(vault_root, path)
    is_new = not candidate.exists()
    vault_resolved = vault_root.resolve()
    given = posixpath.normpath(path)
    # With its folder resolved, since notes in a linked folder aren't listed.
    # A visible file that is itself a link to a hidden note is listed, so it
    # can be saved, but takes no attachments (`attaching`): they would go next
    # to the hidden file.
    named = vault_resolved / given
    in_folder = os.path.relpath(named.parent.resolve() / named.name, vault_resolved)
    paths = [given, Path(in_folder).as_posix()]
    if is_new or attaching:
        paths.append(candidate.relative_to(vault_resolved).as_posix())
    for checked in paths:
        trash = checked.startswith(".trash/")
        if is_hidden_path(checked):
            raise InvalidNotePathError(
                path,
                "Notes can't be saved in a hidden folder or file (a name that "
                "starts with a dot)"
                + ("; delete a note to put it in the trash" if trash else ""),
            )
    if attaching:
        _refuse_too_long(candidate.with_name(f"{candidate.stem}.attachments"), path)
    if is_new:
        try:
            path.encode()
        except UnicodeEncodeError as exc:
            raise InvalidNotePathError(path, "The path has a broken character") from exc
        # The nearest folder that is there; one that is a file can hold no note.
        above = next(folder for folder in candidate.parents if folder.exists())
        if not above.is_dir():
            raise InvalidNotePathError(path, "A folder in the path is a file")
    if is_new and any(
        char == "\\" or ord(char) < 32 or ord(char) == 127 for char in path
    ):
        raise InvalidNotePathError(
            path, "A note's path can't contain a backslash or a control character"
        )
    return candidate


def note_version(raw_bytes: bytes) -> str:
    """A note's version: the sha256 of its file's bytes as they are on
    disk. Not the indexer's content hash, which hashes the text after
    newline translation, so a file differing only in line endings has the
    same content hash but a different version."""
    return hashlib.sha256(raw_bytes).hexdigest()


def _read_raw(file_path: Path) -> tuple[str, str]:
    """A note file's text and version. The text is decoded the way
    `read_text` does, universal newlines included, so CRLF and a lone CR
    still read as LF; the version hashes the bytes untouched."""
    raw_bytes = file_path.read_bytes()
    return decode_note(raw_bytes), note_version(raw_bytes)


def normalize_newlines(text: str) -> str:
    """`text` with universal newlines, as `read_text` reads a file: CRLF
    and a lone CR both become LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_note(raw_bytes: bytes) -> str:
    return normalize_newlines(_decode_utf8(raw_bytes).removeprefix(BYTE_ORDER_MARK))


def _decode_utf8(raw_bytes: bytes) -> str:
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidNoteContentError(f"invalid UTF-8 at byte {exc.start}") from exc


def read_note_text(file_path: Path) -> str:
    """A note file's text the way every reader sees it: LF line endings and
    no byte order mark."""
    return decode_note(file_path.read_bytes())


def _write_raw(file_path: Path, raw_content: str) -> str:
    """Write a note file and return its version, the hash of exactly what is
    on disk. A file that is already there keeps its line endings and its byte
    order mark, which `raw_content` never has (`read_note_text`): with both
    kinds of line ending in it, the more common one. Callers hold the
    file's lock."""
    before = None
    with suppress(FileNotFoundError):
        before = file_path.read_bytes()
    current = before or b""
    crlf = current.count(b"\r\n")
    if crlf > current.count(b"\n") - crlf:
        raw_content = raw_content.replace("\n", "\r\n")
    if current.startswith(BYTE_ORDER_MARK.encode()):
        raw_content = f"{BYTE_ORDER_MARK}{raw_content}"
    raw_bytes = raw_content.encode("utf-8")
    write_whole(file_path, raw_bytes)
    history.saved(file_path, raw_bytes, before)
    return note_version(raw_bytes)


def iter_note_paths(
    vault_root: Path, folder_ids: set[tuple[int, int]] | None = None
) -> Iterator[str]:
    """Every note in the vault, as sorted vault-relative posix paths.

    Hidden folders (`.git/`, `.obsidian/`, `.trash/`, `.cerebrum/`) are
    never entered and hidden files never listed, matching `is_hidden_path`.
    A `.md` symlink resolving outside the vault, to a non-`.md` file, or
    in a loop is left out, since `resolve_note_path` would refuse to read
    it -- one bad link must never stop the whole scan, and with it startup.

    `folder_ids`, when given, collects the `(st_dev, st_ino)` of every
    folder entered, the vault's own included, so startup can tell two
    vaults that are one folder on the host (`main.py`)."""
    vault_resolved = vault_root.resolve()
    prefix = os.path.join(vault_resolved, "")
    paths: list[str] = []
    for directory, files in _walk_vault_folders(vault_resolved, folder_ids):
        for file_name in files:
            if file_name.startswith(".") or not file_name.endswith(".md"):
                continue
            file_path = os.path.join(directory, file_name)
            # The folders walked are resolved and not hidden, so only a
            # symlink can lead elsewhere. Resolving every file took most of
            # the time of listing a large vault.
            if os.path.islink(file_path) and not _is_note_link(
                vault_resolved, Path(file_path)
            ):
                continue
            paths.append(Path(file_path[len(prefix) :]).as_posix())
    yield from sorted(paths)


def _is_note_link(vault_resolved: Path, link: Path) -> bool:
    """Whether the symlink `link` leads to a note `resolve_note_path` would
    read."""
    resolved = resolve_links(link)
    return (
        resolved is not None
        and resolved.is_relative_to(vault_resolved)
        and resolved.suffix == ".md"
        and not _in_server_folder(vault_resolved, resolved)
    )


def vault_folder_ids(vault_root: Path) -> set[tuple[int, int]]:
    """The `(st_dev, st_ino)` of every folder `iter_note_paths` would
    enter in the vault, without reading a note: for a vault startup
    doesn't scan (`main.py`), so it can still tell two vaults that are
    one folder on the host."""
    folder_ids: set[tuple[int, int]] = set()
    for _ in _walk_vault_folders(vault_root.resolve(), folder_ids):
        pass
    return folder_ids


def _walk_vault_folders(
    vault_resolved: Path, folder_ids: set[tuple[int, int]] | None
) -> Iterator[tuple[str, list[str]]]:
    """`(directory, file names)` for every folder in the vault but the
    hidden ones, adding each one's `(st_dev, st_ino)` to `folder_ids`
    when given. A folder that vanishes mid-walk is left out, never
    raised: `os.walk` skips one it can't list, and one it listed but can
    no longer stat is skipped here."""
    for directory, folders, files in os.walk(vault_resolved):
        if folder_ids is not None:
            try:
                stat = os.stat(directory)
            except OSError:
                # Deleted (or made unreadable) since `os.walk` listed it:
                # leave it out, as `os.walk` itself does.
                folders[:] = []
                continue
            folder_ids.add((stat.st_dev, stat.st_ino))
        # os.walk doesn't descend into symlinked folders by default.
        folders[:] = [folder for folder in folders if not folder.startswith(".")]
        yield directory, files


def read_note(vault_root: Path, path: str) -> Note:
    """The note at `path`. One whose frontmatter can't be read is returned as
    it is on disk, with the reason in `problem`: refusing it would leave no
    way to see what to repair. A file that isn't UTF-8 is refused, since a
    save of its text would destroy what couldn't be shown."""
    file_path = resolve_note_path(vault_root, path)
    try:
        raw_bytes = file_path.read_bytes()
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise NoteNotFoundError(path) from exc
    except PermissionError as exc:
        raise InvalidNoteContentError(NO_PERMISSION) from exc
    content = decode_note(raw_bytes)
    try:
        return note_from_bytes(path, raw_bytes)
    except InvalidNoteContentError as exc:
        return Note(
            path=path,
            title=PurePosixPath(path).stem,
            tags=[],
            created=None,
            updated=None,
            content=content,
            problem=str(exc),
            version=note_version(raw_bytes),
        )


def note_from_bytes(path: str, raw_bytes: bytes) -> Note:
    """The note `read_note` returns for a file holding `raw_bytes`."""
    raw_content = decode_note(raw_bytes)
    parsed = parse_note(path, raw_content)
    return Note(
        path=path,
        title=parsed.title,
        tags=parsed.tags,
        created=parsed.created,
        updated=parsed.updated,
        content=raw_content,
        version=note_version(raw_bytes),
    )


# The keyword-only conditions are what push this past pylint's argument
# limit; each is optional and named at every call site.
def write_note_reporting_creation(  # pylint: disable=too-many-arguments
    vault_root: Path,
    path: str,
    raw_content: str,
    *,
    must_not_exist: bool = False,
    must_exist: bool = False,
    expected_version: str | None = None,
) -> tuple[Note, bool]:
    """Save a note, and report whether the file is new (for the activity
    log's `create` or `edit`). Each condition is checked under the same `file_lock`
    as the write, so no other write can land between check and save:
    `must_not_exist` and `must_exist` on whether the file is there, and
    `expected_version` on the file still being the version the caller
    loaded. A note deleted since it was loaded fails `expected_version`
    too, as a conflict rather than a missing note."""
    file_path = resolve_written_note_path(vault_root, path)

    with file_lock(file_path):
        if must_not_exist and file_path.exists():
            raise NoteAlreadyExistsError(path)
        if must_exist and not file_path.exists():
            raise NoteNotFoundError(path)
        if expected_version is not None:
            try:
                current_version = note_version(file_path.read_bytes())
            except (FileNotFoundError, NotADirectoryError) as exc:
                raise NoteVersionConflictError(path) from exc
            if current_version != expected_version:
                raise NoteVersionConflictError(path)
        created = not file_path.exists()
        note = _render_and_write(vault_root, file_path, path, raw_content)
        return note, created


def write_note(  # pylint: disable=too-many-arguments
    vault_root: Path,
    path: str,
    raw_content: str,
    *,
    must_not_exist: bool = False,
    must_exist: bool = False,
    expected_version: str | None = None,
) -> Note:
    """`write_note_reporting_creation` without the creation flag."""
    return write_note_reporting_creation(
        vault_root,
        path,
        raw_content,
        must_not_exist=must_not_exist,
        must_exist=must_exist,
        expected_version=expected_version,
    )[0]


def modify_note(vault_root: Path, path: str, change: Callable[[str], str]) -> Note:
    """Apply `change` to an existing note's raw content and save the result.

    The read and the write happen under the same `file_lock` critical
    section, so a concurrent writer to the same path cannot land between
    them and be silently overwritten -- the guarantee a client gets by
    calling read_note() and then write_note() itself does not hold.
    Exceptions raised by `change` propagate unchanged and leave the file
    untouched.
    """
    file_path = resolve_written_note_path(vault_root, path)
    with file_lock(file_path):
        try:
            raw_content = read_note_text(file_path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NoteNotFoundError(path) from exc
        return _render_and_write(vault_root, file_path, path, change(raw_content))


def set_note_properties(
    vault_root: Path,
    path: str,
    changes: Mapping[str, Scalar | None],
    *,
    expected_version: str,
) -> Note:
    """Set frontmatter keys of the note the caller loaded as
    `expected_version`; None takes a key out. Of several callers with one
    version, one gets through and the others a conflict, so a task can be
    claimed this way."""

    def change(raw_content: str) -> str:
        return with_properties(parse_note(path, raw_content), changes)

    file_path = resolve_written_note_path(vault_root, path)
    with file_lock(file_path):
        try:
            raw_bytes = file_path.read_bytes()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise NoteNotFoundError(path) from exc
        if note_version(raw_bytes) != expected_version:
            raise NoteVersionConflictError(path)
        return _render_and_write(
            vault_root, file_path, path, change(decode_note(raw_bytes))
        )


def edit_note_text(
    vault_root: Path,
    path: str,
    change: Callable[[str], str | None],
    *,
    create_with: str | None = None,
) -> Note:
    """Apply `change` to a note's text exactly as it is on disk, line
    endings included, and write the result back unrendered: no
    frontmatter is added and `updated` isn't stamped, so everything
    `change` leaves alone stays byte for byte. `change` returns None to
    leave the file as it is. Exceptions it raises propagate unchanged and
    leave the file untouched. A note that isn't UTF-8, or whose
    frontmatter can't be parsed, raises InvalidNoteContentError and is
    left untouched too.

    A missing note is created first from `create_with`, rendered the way
    every other save is, when given; otherwise it raises
    NoteNotFoundError. The create, the read and the write all happen
    under one `file_lock` critical section, like `modify_note`'s."""
    ensure_vault_writable(vault_root)
    file_path = resolve_written_note_path(vault_root, path)
    with file_lock(file_path):
        try:
            raw_bytes = file_path.read_bytes()
        except (FileNotFoundError, NotADirectoryError) as exc:
            if create_with is None:
                raise NoteNotFoundError(path) from exc
            _render_and_write(vault_root, file_path, path, create_with)
            raw_bytes = file_path.read_bytes()
        text = _decode_utf8(raw_bytes)
        # `change` sees the text without a byte order mark, as readers do.
        mark = BYTE_ORDER_MARK if text.startswith(BYTE_ORDER_MARK) else ""
        new_text = change(text.removeprefix(BYTE_ORDER_MARK))
        if new_text is None:
            return note_from_bytes(path, raw_bytes)
        new_bytes = f"{mark}{new_text}".encode()
        # Parsed before the write, so a note whose frontmatter can't be
        # read fails without being changed.
        note = note_from_bytes(path, new_bytes)
        write_whole(file_path, new_bytes)
        history.saved(file_path, new_bytes, raw_bytes)
        return note


def _render_and_write(
    vault_root: Path, file_path: Path, path: str, raw_content: str
) -> Note:
    """Parse, stamp `created`/`updated` and save. Text without a `created`
    keeps the date of the note it replaces. Callers hold `file_path`'s lock."""
    ensure_vault_writable(vault_root)
    parsed = parse_note(path, raw_content)

    now = datetime.now(UTC)
    if parsed.created is None:
        parsed.created = _stored_created(file_path, path) or now
    parsed.updated = now

    rendered = render_note(parsed)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    version = _write_raw(file_path, rendered)

    return Note(
        path=path,
        title=parsed.title,
        tags=parsed.tags,
        created=parsed.created,
        updated=parsed.updated,
        content=rendered,
        version=version,
    )


def _stored_created(file_path: Path, path: str) -> datetime | None:
    """The `created` of the note now at `file_path`, None when there is no
    note or it can't be read: a save must still be able to repair one."""
    try:
        return parse_note(path, read_note_text(file_path)).created
    except (FileNotFoundError, InvalidNoteContentError):
        return None


def delete_note(
    vault_root: Path, path: str, *, expected_version: str | None = None
) -> None:
    """Delete a note and its attachments for good. A caller's delete goes
    through `trash.discard_note`, which keeps them for a while.
    `expected_version` is checked
    under the same lock as the delete, as in `write_note`; a missing note
    is NoteNotFoundError with or without it."""
    ensure_vault_writable(vault_root)
    file_path = resolve_note_path(vault_root, path)
    with file_lock(file_path):
        if not file_path.is_file():
            raise NoteNotFoundError(path)
        before = None
        with suppress(PermissionError):
            before = file_path.read_bytes()
        if expected_version is not None and (
            before is None or note_version(before) != expected_version
        ):
            raise NoteVersionConflictError(path)
        file_path.unlink()
        history.removed(file_path, before)
        # Attachment-dir cleanup stays INSIDE this lock, not after it:
        # `move_note` moves a *different* note's attachments into this same
        # path while holding this same path's lock (see move_note's
        # `move_attachment_dir` call under `locked_paths`). Deleting them
        # outside the lock let a concurrent move-into-this-path land its
        # attachments first, then have this call's unlocked cleanup
        # `shutil.rmtree` them out from under the just-moved-in note --
        # silent, unrecoverable attachment data loss with no error to
        # either caller. Sharing this path's lock with move_note's
        # attachment-dir mutation closes that race.
        delete_attachment_dir(vault_root, path)


def _stamp_relink(parsed: ParsedNote) -> None:
    """Dates a note whose links are rewritten because a note moved. Not a
    save: `updated` changes where the note has one and is not added where it
    doesn't, or one rename would add lines to every note that links there."""
    if "updated" in parsed.metadata:
        parsed.updated = datetime.now(UTC)


def _retarget_other_notes(
    vault_root: Path,
    old_target: str,
    new_target: str,
    pending_moves: Mapping[str, str] | None = None,
    notes_to_read: NotesToRead | None = None,
) -> list[str]:
    """Repoint every OTHER note's links that targeted `old_target` so they
    resolve to `new_target` instead, and rewrite any of their wikilinks
    the move would otherwise send to a different note (see
    `retarget_wikilinks`). `pending_moves` is as in `NoteMove`. Every
    note is read, or those `notes_to_read` picks. Returns
    the vault-relative paths of the notes that were actually rewritten."""
    retargeted: list[str] = []
    note_paths: Sequence[str] = list(iter_note_paths(vault_root))
    move = NoteMove.from_paths_after(old_target, new_target, note_paths, pending_moves)
    # Resolved once -- `vault_root` is invariant across the loop below, so
    # resolving it fresh on every iteration (as passing the raw `vault_root`
    # into `resolve_note_path` per-note would do) is redundant work
    # repeated once per note in the vault.
    vault_root_resolved = vault_root.resolve()
    if notes_to_read is not None:
        note_paths = notes_to_read(
            vault_root, (old_target, new_target), note_paths, pending_moves or {}
        )
    for other_path in note_paths:
        if other_path == new_target:
            continue
        other_file = vault_root / other_path
        try:
            # The lock key MUST be the resolved path, as everywhere else: with a
            # relative or symlinked `vault_root` a bare join would never collide
            # with another caller's lock on the SAME file. In this try, as
            # `resolve_note_path` raises for a note that leads out of the vault
            # (a symlink): that is one note's problem, not the whole move's.
            with file_lock(resolve_note_path(vault_root_resolved, other_path)):
                other_raw = read_note_text(other_file)
                other_parsed = parse_note(other_path, other_raw)

                # A note of the same batch that moved on disk, but whose own
                # move is applied later, still links from its old place: its
                # own turn rewrites its links for the new one.
                source = move.logical_path(other_path)
                # A note moved into a hidden folder (`.trash/`) is no longer
                # indexed, so markdown links pointing there would only be
                # dead. Leave them on the old path, as `retarget_wikilinks`
                # does, so they work again once the note is restored.
                new_body = (
                    other_parsed.body
                    if is_hidden_path(new_target)
                    else retarget_links(
                        other_parsed.body, source, old_target, new_target
                    )
                )
                new_body = retarget_wikilinks(new_body, source, source, move)
                if new_body == other_parsed.body:
                    continue
                other_parsed.body = new_body
                _stamp_relink(other_parsed)
                _write_raw(other_file, render_note(other_parsed))
        except Exception:  # noqa: BLE001 -- one bad note must not abort the move
            # Covers both the read/parse step and the compute-and-write step:
            # a write failure partway through this loop (permission error,
            # disk full, a concurrent external edit) must not silently
            # strand an already-rewritten note out of `retargeted` -- the
            # caller (retarget_note_links's watcher-driven pairing path)
            # relies on this list to re-sync the index for exactly the
            # notes whose files actually changed on disk.
            logger.exception(
                "Failed to relink %s to %s; skipping", other_path, new_target
            )
            continue
        retargeted.append(other_path)
    return retargeted


def _rebase_attachment_references(body: str, old_path: str, new_path: str) -> str:
    """Rewrite `<old-stem>.attachments/` occurrences in `body` to
    `<new-stem>.attachments/` when the note's own filename stem changed
    (not just its directory). No-op (returns `body` unchanged) when the
    stem didn't change.

    A plain (non-anchored) substring replace would also mangle an
    unrelated reference whose own folder name merely *ends with* the old
    stem -- e.g. renaming `idea.md` would corrupt a cross-note reference
    like `![](other-idea.attachments/x.png)` into
    `![](other-better-idea.attachments/x.png)`, since `"idea.attachments/"`
    is a substring of `"other-idea.attachments/"`. Requiring a non-word
    character (or start-of-string) immediately before the match keeps this
    a plain string substitution (per KTD7 -- not a markdown-link reparse)
    while still only matching the stem as its own token, not as a suffix
    of a longer one.
    """
    old_stem = PurePosixPath(old_path).stem
    new_stem = PurePosixPath(new_path).stem
    if old_stem == new_stem:
        return body
    # A stem with spaces or similar is written percent-encoded in a plain
    # link and as it is in an angle-bracket one; each form is replaced by
    # the new stem in the same form.
    forms = [(old_stem, new_stem)]
    if format_link_target(old_stem) != old_stem:
        forms.append((format_link_target(old_stem), format_link_target(new_stem)))
    for old_form, new_form in forms:
        pattern = re.compile(rf"(?<![\w-]){re.escape(old_form)}\.attachments/")
        # Backslashes doubled: `sub` reads them in the replacement as escapes.
        body = pattern.sub(new_form.replace("\\", "\\\\") + ".attachments/", body)
    return body


def _rebase_own_links(
    vault_root: Path,
    body: str,
    moved: tuple[str, str],
    pending_moves: Mapping[str, str] | None = None,
) -> str:
    """A moved note's own links, rewritten so they still reach the notes
    they reached before the move, itself included: relative markdown links
    always (they're relative to the note's folder), wikilinks only where the new folder
    changes which same-named note they resolve to."""
    old_path, new_path = moved
    body = rebase_links(body, old_path, new_path)
    # Rebased, a link to the note itself points at where it was.
    body = retarget_links(body, new_path, old_path, new_path)
    if "[[" not in body:
        return body
    move = NoteMove.from_paths_after(
        old_path, new_path, list(iter_note_paths(vault_root)), pending_moves
    )
    return retarget_wikilinks(body, old_path, new_path, move)


@contextmanager
def locked_paths(*paths: Path) -> Iterator[None]:
    """Acquire `file_lock` for every distinct path in `paths`, in a
    fixed (sorted-by-string) order -- so two callers wanting the same
    set of paths always request them in the same order regardless of
    call-site argument order, and can't AB-BA deadlock on each other."""
    with ExitStack() as stack:
        for lock_path in sorted(set(paths), key=str):
            stack.enter_context(file_lock(lock_path))
        yield


def _refuse_broken_title(title: str | None) -> None:
    try:
        (title or "").encode()
    except UnicodeEncodeError as exc:
        raise InvalidNoteContentError("The title has a broken character") from exc


def _refuse_attachments_move(vault_root: Path, path: str, new_path: str) -> None:
    """Refuses a move that the note's attachments can't make."""
    if not attachment_dir_for_note(vault_root, path).exists():
        return
    folder = attachment_dir_for_note(vault_root, new_path)
    _refuse_too_long(folder, new_path)
    if name := file_in_the_way(vault_root, path, new_path):
        raise InvalidNotePathError(
            new_path,
            f"{folder.name} is there already, with another file named {name}; "
            "move it away first",
        )


def move_note(  # pylint: disable=too-many-arguments,too-many-locals
    vault_root: Path,
    path: str,
    new_path: str,
    title: str | None = None,
    notes_to_read: NotesToRead | None = None,
    *,
    note_the_move: NoteTheMove = lambda _old, _new: nullcontext(),
) -> tuple[Note, list[str]]:
    """Relocate a note on disk and keep markdown links pointing at it correct.

    Rewrites the moved note's own outgoing relative links so they still
    resolve to the same absolute targets (they're relative to its own
    folder, which just changed), and repoints every OTHER note's links
    that targeted the old path so they resolve to the new one instead.
    A note with unreadable/malformed content is skipped (logged, not
    fatal) rather than aborting the whole move -- see rebuild_index for
    the same defensive pattern.

    Also relocates the note's attachment folder (`<stem>.attachments/`,
    sibling to the note file) so it travels with the note. If the move
    also changes the note's filename stem (not just its directory), the
    attachment folder is renamed to match the new stem, and any literal
    `<old-stem>.attachments/` occurrence in the note's own body (e.g. an
    embedded `![](old-stem.attachments/abc.png)` reference) is rewritten
    to `<new-stem>.attachments/` so the note's own embeds keep resolving.

    If `title` is given, the note's frontmatter `title` is also updated
    as part of the same write -- this is the only way to rename a note's
    displayed title (sidebar, graph) in step with its path. `new_path`
    may equal `path`, in which case this is a title-only update with no
    file relocation or link rewriting.

    `notes_to_read` narrows the notes read to find links (`NotesToRead`);
    without it every note is. `note_the_move` is entered around the rename.

    Returns the moved note and the vault-relative paths of any OTHER
    notes whose link text was rewritten, so the caller can keep the
    index in sync for those too.
    """
    ensure_vault_writable(vault_root)
    source = resolve_note_path(vault_root, path)
    destination = resolve_written_note_path(vault_root, new_path)
    is_relocation = source != destination

    # `source == destination` for a title-only update, so `locked_paths`
    # collapses to a single lock there. This block (and only this block)
    # must be exited BEFORE `_retarget_other_notes` is called below --
    # see the module-level note in file_lock.py and this function's own
    # docstring for why holding these locks across that call would risk
    # a cross-move deadlock.
    with locked_paths(source, destination):
        if not source.is_file():
            raise NoteNotFoundError(path)
        if is_relocation and destination.exists():
            raise NoteAlreadyExistsError(new_path)

        # A note that can't be parsed can't have its links rewritten: refuse
        # before anything has moved.
        parse_note(path, read_note_text(source))
        _refuse_broken_title(title)
        if is_relocation:
            _refuse_attachments_move(vault_root, path, new_path)

        had_attachment_dir = False
        finished = None
        if is_relocation:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with note_the_move(path, new_path) as finished:
                source.rename(destination)
            history.moved(source, destination)
            had_attachment_dir = attachment_dir_for_note(vault_root, path).exists()
            move_attachment_dir(vault_root, path, new_path)

        raw_content, version = _read_raw(destination)
        parsed = parse_note(new_path, raw_content)

        changed = False
        if is_relocation:
            body = parsed.body
            if had_attachment_dir:
                body = _rebase_attachment_references(body, path, new_path)
            body = _rebase_own_links(vault_root, body, (path, new_path))
            if body != parsed.body:
                parsed.body = body
                changed = True
        if title is not None and title != parsed.title:
            parsed.title = title
            parsed.title_in_frontmatter = True
            changed = True

        if changed:
            _stamp_relink(parsed)
            raw_content = render_note(parsed)
            version = _write_raw(destination, raw_content)

    # Locks released above -- `_retarget_other_notes` discovers and locks
    # its OWN set of paths (one at a time, per note), which must never
    # overlap in time with this move still holding source/destination, or
    # two concurrent cross-linked moves can form an AB-BA deadlock.
    retargeted = (
        _retarget_other_notes(vault_root, path, new_path, None, notes_to_read)
        if is_relocation
        else []
    )
    if finished is not None:
        finished()

    return (
        Note(
            path=new_path,
            title=parsed.title,
            tags=parsed.tags,
            created=parsed.created,
            updated=parsed.updated,
            content=raw_content,
            version=version,
        ),
        retargeted,
    )


def finish_move(vault_root: Path, old_path: str, new_path: str) -> list[str]:
    """What `move_note` had left to do when its process died: repoint the links of
    other notes. Gives those it changed; none when a note is at `old_path` again,
    or no longer at `new_path`. Doing it twice changes nothing."""
    ensure_vault_writable(vault_root)
    old, new = (vault_root / path for path in (old_path, new_path))
    if os.path.lexists(old) or not new.is_file():
        return []
    return _retarget_other_notes(vault_root, old_path, new_path)


def retarget_note_links(
    vault_root: Path,
    old_path: str,
    new_path: str,
    pending_moves: Mapping[str, str] | None = None,
    notes_to_read: NotesToRead | None = None,
) -> tuple[Note, list[str]]:
    """Repoint links for a note that has already been relocated on disk
    from `old_path` to `new_path` (e.g. an external `mv` detected by the
    filesystem watcher as a rename), producing the same link-repointing
    outcome as `move_note`'s post-relocation steps -- without performing
    the physical file move itself.

    Rewrites the note's own outgoing relative links so they still resolve
    to the same absolute targets (they're relative to its own folder,
    which already changed on disk), and repoints every OTHER note's
    links that targeted `old_path` so they resolve to `new_path` instead.
    `pending_moves` maps notes the same batch also moved on disk, but
    whose moves are applied after this one, back to their old paths (see
    `NoteMove`), so a renamed folder doesn't confuse wikilink resolution.
    `notes_to_read` is as in `move_note`.

    Also relocates the note's attachment folder (`<stem>.attachments/`,
    sibling to the note file), if any, so it travels with the note --
    mirroring `move_note`'s own attachment handling. If the rename also
    changed the note's filename stem, any literal
    `<old-stem>.attachments/` occurrence in the note's own body (e.g. an
    embedded `![](old-stem.attachments/abc.png)` reference) is rewritten
    to `<new-stem>.attachments/`. A failure relocating the attachment
    folder is logged and does not abort link-repointing -- but in that
    case the body is left referencing the *old* stem, since the folder
    never actually moved; rewriting the reference to a location nothing
    was relocated to would break a previously-working embed.

    Returns the (possibly rewritten) note now at `new_path`, and the
    vault-relative paths of any OTHER notes whose link text was
    rewritten, so the caller can keep the index in sync for those too.
    """
    ensure_vault_writable(vault_root)
    destination = resolve_note_path(vault_root, new_path)

    with file_lock(destination):
        if not destination.is_file():
            raise NoteNotFoundError(new_path)

        if not (vault_root / old_path).exists():
            history.moved(vault_root / old_path, destination)

        # Before the attachments move: a note that can't be parsed can't have
        # its references to them rewritten.
        raw_content, version = _read_raw(destination)
        parsed = parse_note(new_path, raw_content)

        had_attachment_dir = attachment_dir_for_note(vault_root, old_path).exists()
        attachment_moved = False
        if had_attachment_dir:
            try:
                move_attachment_dir(vault_root, old_path, new_path)
                attachment_moved = True
            except Exception:  # noqa: BLE001 -- link-repointing must still proceed
                logger.exception(
                    "Failed to relocate attachment dir for %s -> %s",
                    old_path,
                    new_path,
                )

        changed = False
        if attachment_moved:
            rewritten_body = _rebase_attachment_references(
                parsed.body, old_path, new_path
            )
            if rewritten_body != parsed.body:
                parsed.body = rewritten_body
                changed = True
        rebased_body = _rebase_own_links(
            vault_root, parsed.body, (old_path, new_path), pending_moves
        )
        if rebased_body != parsed.body:
            parsed.body = rebased_body
            changed = True
        if changed:
            _stamp_relink(parsed)
            raw_content = render_note(parsed)
            version = _write_raw(destination, raw_content)

    # Lock released above -- must not be held across `_retarget_other_notes`,
    # which acquires its own per-note locks, for the same cross-move AB-BA
    # deadlock reason `move_note` releases source/destination before its
    # own call to `_retarget_other_notes` (see that function's comment).
    retargeted = _retarget_other_notes(
        vault_root, old_path, new_path, pending_moves, notes_to_read
    )

    return (
        Note(
            path=new_path,
            title=parsed.title,
            tags=parsed.tags,
            created=parsed.created,
            updated=parsed.updated,
            content=raw_content,
            version=version,
        ),
        retargeted,
    )
