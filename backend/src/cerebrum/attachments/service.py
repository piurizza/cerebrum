from __future__ import annotations

import asyncio
import errno
import filecmp
import hashlib
import io
import os
import shutil
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath

from cerebrum.notes.wikilinks import closest_path, is_hidden_path, name_key
from cerebrum.read_only import ensure_vault_writable
from cerebrum.settings import Settings
from cerebrum.symlinks import resolve_links
from cerebrum.whole_files import write_whole

_OFFICE = "application/vnd.openxmlformats-officedocument."

# content_type -> filename extension used when writing an attachment to
# disk. jpg (not jpeg) matches common convention for file extensions even
# though the MIME subtype itself is "jpeg".
_IMAGE_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
# These are only ever downloaded, never shown by the browser on Cerebrum's own
# address: see `served_as`.
_DOCUMENT_TYPES = {
    "application/pdf": ".pdf",
    f"{_OFFICE}wordprocessingml.document": ".docx",
    f"{_OFFICE}spreadsheetml.sheet": ".xlsx",
    f"{_OFFICE}presentationml.presentation": ".pptx",
    "text/csv": ".csv",
}
_EXTENSION_BY_CONTENT_TYPE = _IMAGE_TYPES | _DOCUMENT_TYPES
# The part of the zip file that says which kind of Office file it is.
_OFFICE_PART = {
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}


# Images served from anywhere in the vault, not just `*.attachments/`
# folders, so notes imported from Obsidian (which keeps pasted images in
# any folder) can show them. An allowlist on purpose: the vault may also
# hold the accounts database (`.cerebrum/auth.sqlite3` unless
# CEREBRUM_AUTH_DB_PATH moves it) and the index. SVG is left out
# because it can carry scripts.
_VAULT_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})


class InvalidAttachmentPathError(Exception):
    pass


class AttachmentTooLargeError(Exception):
    pass


class UnsupportedAttachmentTypeError(Exception):
    pass


def served_as(path: Path) -> tuple[str, bool]:
    """The content type to serve the file at `path` as, and whether the browser
    may show it: only an image. Anything else in an attachments folder, an HTML
    page someone put there too, is a download, so that it never runs on
    Cerebrum's own address."""
    suffix = path.suffix.lower()
    if suffix in _VAULT_IMAGE_EXTENSIONS:
        suffix = ".jpg" if suffix == ".jpeg" else suffix
        return next(t for t, ext in _IMAGE_TYPES.items() if ext == suffix), True
    for content_type, extension in _DOCUMENT_TYPES.items():
        if extension == suffix:
            return content_type, False
    return "application/octet-stream", False


def _is_office_file(data: bytes, extension: str) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            # Only the list of its parts: nothing is unpacked.
            return _OFFICE_PART[extension] in archive.namelist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        return False


_SIGNATURES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "application/pdf": (b"%PDF-",),
}


def _content_matches(content_type: str, data: bytes) -> bool:
    """Whether `data` is what `content_type` says, by its first bytes, the parts
    of an Office file, or for CSV that it is text. Guards against a spoofed
    Content-Type header (client declares `image/png` but sends arbitrary
    bytes)."""
    if content_type in _SIGNATURES:
        return data.startswith(_SIGNATURES[content_type])
    if content_type == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if content_type == "text/csv":
        return b"\0" not in data
    extension = _EXTENSION_BY_CONTENT_TYPE[content_type]
    return extension in _OFFICE_PART and _is_office_file(data, extension)


def attachment_dir_for_note(vault_root: Path, note_path: str) -> Path:
    """Return the attachment folder for a note, sibling to the note itself.

    Precondition: `note_path` must already have passed
    `notes/service.py`'s `resolve_note_path` -- this function does not
    itself re-validate traversal safety, it inherits that guarantee from
    its caller.

    Resolves `note_path` before deriving `.parent`/`.stem`: a `note_path`
    containing an internal `..` segment that still resolves safely inside
    the vault (e.g. `"foo/../bar.md"` when `bar.md` exists at the vault
    root) passes `resolve_note_path`'s validation, but pathlib does not
    normalize `..` on plain `/` joins -- deriving `.parent` from the
    unresolved path would compute a literal `<vault>/foo/../bar.attachments`
    path, whose `mkdir(parents=True)` creates a real, stray `foo/`
    directory in the vault as a side effect even though the attachment
    itself still lands in the physically-correct place.
    """
    note_file = (vault_root / note_path).resolve()
    return note_file.parent / f"{note_file.stem}.attachments"


def resolve_attachment_path(vault_root: Path, attachment_path: str) -> Path:
    """Resolve a vault-relative attachment path to an absolute filesystem
    path.

    Mirrors `notes/service.py`'s `resolve_note_path` traversal-safety
    logic, except the suffix check is replaced with: the file is in a
    folder whose name ends in `.attachments`, or it is an image
    (`_VAULT_IMAGE_EXTENSIONS`); neither in a hidden (dot-prefixed) folder.
    Both checks run on the path *after* symlinks are resolved, so a link
    named `cat.png` that points at `.cerebrum/auth.sqlite3` is refused.
    This is the validation boundary for untrusted input (e.g. the GET
    route) -- unlike `attachment_dir_for_note`, it makes no assumption the
    caller already validated `attachment_path`.
    """
    vault_resolved = vault_root.resolve()
    candidate = resolve_links(vault_resolved / attachment_path)
    if candidate is None or vault_resolved not in candidate.parents:
        raise InvalidAttachmentPathError(attachment_path)
    relative = candidate.relative_to(vault_resolved).as_posix()
    if candidate.parent.name.endswith(".attachments") and not is_hidden_path(relative):
        return candidate
    if _is_vault_image(relative):
        return candidate
    raise InvalidAttachmentPathError(attachment_path)


def _is_vault_image(relative_path: str) -> bool:
    return PurePosixPath(
        relative_path
    ).suffix.lower() in _VAULT_IMAGE_EXTENSIONS and not is_hidden_path(relative_path)


def find_vault_image(vault_root: Path, name: str, from_note: str) -> str | None:
    """The vault-relative path of the image an embed like `![[cat.png]]`
    or `![[assets/cat.png]]` written in `from_note` means, or None.

    Matches the file name (or the end of the path, for a name with
    folders) ignoring case, and picks among several matches the way
    wikilinks do (`closest_path`). Hidden folders and symlinks are never
    entered or matched, so every result is servable by
    `resolve_attachment_path`.
    """
    name = name.strip().strip("/")
    if not name or not _is_vault_image(name):
        return None
    parts = name.split("/")
    if any(part in (".", "..", "") for part in parts):
        return None
    wanted_file = name_key(parts[-1])
    wanted = name_key(name)
    vault_resolved = vault_root.resolve()
    matches: list[str] = []
    for directory, folders, files in os.walk(vault_resolved):
        # os.walk doesn't descend into symlinked folders by default.
        folders[:] = [folder for folder in folders if not folder.startswith(".")]
        for file_name in files:
            if name_key(file_name) != wanted_file:
                continue
            file_path = Path(directory) / file_name
            if file_path.is_symlink():
                continue
            relative = file_path.relative_to(vault_resolved).as_posix()
            key = name_key(relative)
            if key == wanted or key.endswith(f"/{wanted}"):
                matches.append(relative)
    if not matches:
        return None
    return closest_path(matches, from_note)


async def save_attachment(
    vault_root: Path,
    note_path: str,
    content_type: str,
    chunks: AsyncIterator[bytes],
    settings: Settings,
) -> str:
    """Validate, hash, and persist an uploaded attachment for a note.

    Precondition: `note_path` must already have passed
    `notes/service.py`'s `resolve_note_path`.

    Rejects disallowed content types before consuming `chunks`, and
    rejects oversized uploads (per `settings.max_attachment_size_bytes`)
    as soon as the running total crosses the limit -- before anything is
    written to disk. Once fully read, the accumulated bytes
    are checked against `content_type` to catch a spoofed
    header. The destination filename is the SHA-256 hex digest of the
    content, so pasting byte-identical content twice is a no-op write
    (content-addressed dedup) rather than a race between two writers.

    Returns the path relative to the note's own directory (what gets
    embedded in the note's markdown), not the vault-relative path.
    """
    ensure_vault_writable(vault_root)
    if content_type not in _EXTENSION_BY_CONTENT_TYPE:
        raise UnsupportedAttachmentTypeError(content_type)

    data = bytearray()
    total = 0
    async for chunk in chunks:
        total += len(chunk)
        if total > settings.max_attachment_size_bytes:
            raise AttachmentTooLargeError(total)
        data.extend(chunk)

    # In a thread: the list of a crafted Office file takes a while to read.
    if not await asyncio.to_thread(_content_matches, content_type, bytes(data)):
        raise UnsupportedAttachmentTypeError(content_type)

    digest = hashlib.sha256(data).hexdigest()
    extension = _EXTENSION_BY_CONTENT_TYPE[content_type]
    filename = f"{digest}{extension}"

    attachment_dir = attachment_dir_for_note(vault_root, note_path)
    attachment_dir.mkdir(parents=True, exist_ok=True)
    destination = attachment_dir / filename
    if not destination.exists():
        write_whole(destination, bytes(data))

    return f"{attachment_dir.name}/{filename}"


def file_in_the_way(
    vault_root: Path, old_note_path: str, new_note_path: str
) -> str | None:
    """A name that both notes' attachment folders have for something else. The
    second can be there without its note, when that was deleted outside
    Cerebrum."""
    old_dir = attachment_dir_for_note(vault_root, old_note_path)
    new_dir = attachment_dir_for_note(vault_root, new_note_path)
    if not old_dir.is_dir() or not new_dir.is_dir():
        return None
    for entry in old_dir.iterdir():
        there = new_dir / entry.name
        if os.path.lexists(there) and not (
            entry.is_file()
            and there.is_file()
            and filecmp.cmp(entry, there, shallow=False)
        ):
            return entry.name
    return None


def move_attachment_dir(
    vault_root: Path, old_note_path: str, new_note_path: str
) -> None:
    """Relocate a note's attachment folder alongside a note move.

    No-op if the note has no attachment folder.
    """
    ensure_vault_writable(vault_root)
    old_dir = attachment_dir_for_note(vault_root, old_note_path)
    if not old_dir.exists():
        return
    new_dir = attachment_dir_for_note(vault_root, new_note_path)
    new_dir.parent.mkdir(parents=True, exist_ok=True)
    if new_dir.exists():
        # `shutil.move` onto an existing directory nests `old_dir` *inside*
        # it (e.g. `new_dir/old_dir_name/`) instead of merging or replacing
        # it -- silently orphaning the just-rewritten `![](new-stem.
        # attachments/<hash>.png)` reference, which expects the files
        # directly under `new_dir`. A pre-existing `new_dir` here is always
        # orphaned content with no note of its own (its own note would have
        # collided in `move_note`'s `NoteAlreadyExistsError` check before
        # this ever runs), so merge file-by-file and drop `old_dir` rather
        # than nesting.
        if name := file_in_the_way(vault_root, old_note_path, new_note_path):
            raise FileExistsError(errno.EEXIST, "in the way", str(new_dir / name))
        for entry in old_dir.iterdir():
            shutil.move(str(entry), str(new_dir / entry.name))
        old_dir.rmdir()
    else:
        shutil.move(str(old_dir), str(new_dir))


def delete_attachment_dir(vault_root: Path, note_path: str) -> None:
    """Remove a note's attachment folder and everything in it.

    No-op if the note has no attachment folder.
    """
    ensure_vault_writable(vault_root)
    attachment_dir = attachment_dir_for_note(vault_root, note_path)
    if attachment_dir.is_symlink():
        attachment_dir.unlink()
    elif attachment_dir.exists():
        shutil.rmtree(attachment_dir)
