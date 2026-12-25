"""A copy of everything Cerebrum can't make again, while it runs:

    python -m cerebrum.backup > cerebrum.tar.gz

The archive has the folders of an install made by the install script: `vault/`
is the main vault, `vaults/<name>/` each other one, and `data/` what is kept
beside the accounts database (`other/<name>/` what is kept in neither).
Without the search index, which is made again, and without `.env`, which this
program can't see."""

from __future__ import annotations

import errno
import io
import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

from cerebrum.history.worker import history_folder
from cerebrum.runtime_vaults import list_removed, live_runtime_names, runtime_config
from cerebrum.settings import Settings, VaultConfig, get_settings

_SIDE_FILES = ("", "-wal", "-shm", "-journal")
# Of a repository: what git or the server is only writing.
_NOT_KEPT = ("tmp_", "cerebrum-unfinished")
# How often to try what changes during the copy.
_TRIES = 10


# A file changed this recently, in seconds, may still be being written: a save
# empties it first. How long to wait before looking again.
_JUST_CHANGED = 1
_PAUSE = 0.05
# Up to this size a file is read into memory, and beyond it into a temporary file.
_IN_MEMORY = 16 * 1024 * 1024


class _ChangingError(Exception):
    """What is copied was different at every try."""


class Backup:
    def __init__(self, settings: Settings, archive: tarfile.TarFile) -> None:
        self._accounts = settings.auth_db_path.resolve()
        self._archive = archive
        self.problems: list[str] = []
        self._vaults = _vaults(settings, self.problems)

    def write(self) -> None:
        self._add_database(self._accounts, self._name(self._accounts, "accounts"))
        # The state is written by itself, as copying its files could mix two
        # moments.
        own = {Path(f"{self._accounts}{end}") for end in _SIDE_FILES}
        for config in self._vaults:
            index = config.index_path.resolve()
            own |= {Path(f"{index}{end}") for end in _SIDE_FILES}
            history = history_folder(config).resolve()
            own.add(history)
            if history.is_dir():
                self._add_history(history, self._name(history, config.name))
        for config in self._vaults:
            self._add_folder(config.root.resolve(), own)

    def _name(self, file: Path, owner: str) -> str:
        """The name in the archive of a file of the server. `owner` keeps two
        files apart that have the same name in different places."""
        for config in self._vaults:
            root = config.root.resolve()
            if file.is_relative_to(root):
                top = "vault" if config.is_default else f"vaults/{config.name}"
                return (Path(top) / file.relative_to(root)).as_posix()
        if file.is_relative_to(self._accounts.parent):
            return f"data/{file.relative_to(self._accounts.parent).as_posix()}"
        return f"other/{owner}/{file.name}"

    def _add_folder(self, folder: Path, own: set[Path]) -> None:
        if not folder.is_dir():
            self.problems.append(f"{folder} is not there")
            return
        # A file moved during the copy, from a folder still to be read to one
        # already read, is in neither: read the folders again until there is
        # nothing new.
        copied: set[Path] = set()
        for _ in range(_TRIES):
            problems: list[str] = []
            new = [file for file in _files(folder, own, problems) if file not in copied]
            if not new:
                self.problems += problems
                return
            for file in new:
                copied.add(file)
                try:
                    self._add_file(file, self._name(file, "vault"))
                except FileNotFoundError:
                    copied.discard(file)  # moved or deleted since
                except _ChangingError:
                    self.problems.append(f"{file} changed at every try")
                except OSError as exc:
                    self.problems.append(f"{file}: {exc.strerror}")
        self.problems.append(f"files that were moved in {folder} at every try")

    def _add_file(self, file: Path, name: str) -> None:
        if not stat.S_ISREG(file.lstat().st_mode):
            # A link or a folder. Nothing for a socket.
            self._archive.add(file, name, recursive=False)
            return
        # The whole content before the first byte of it goes out: the size stands
        # in front of it in the archive, and a stream can't go back.
        with tempfile.SpooledTemporaryFile(max_size=_IN_MEMORY) as content:
            for _ in range(_TRIES):
                content.seek(0)
                content.truncate()
                with file.open("rb") as opened:
                    before = os.fstat(opened.fileno())
                    shutil.copyfileobj(opened, content)
                    about = self._archive.gettarinfo(name, name, opened)
                if abs(time.time() - before.st_mtime) < _JUST_CHANGED:
                    time.sleep(_PAUSE)
                size = content.tell()
                if _state(before) == _state(file.stat()) and size == before.st_size:
                    break
            else:
                raise _ChangingError
            # Two names of one file would be a link in the archive.
            about.type, about.linkname, about.size = tarfile.REGTYPE, "", size
            content.seek(0)
            self._archive.addfile(about, content)

    def _add_database(self, file: Path, name: str) -> None:
        """A copy as of one moment, whatever is being written."""
        try:
            with closing(
                sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True, timeout=30)
            ) as db:
                content = db.serialize()
        except sqlite3.Error as exc:
            self.problems.append(f"{file}: {exc}")
            return
        about = tarfile.TarInfo(name)
        about.size, about.mode, about.mtime = len(content), 0o600, int(time.time())
        about.uid, about.gid = os.getuid(), os.getgid()
        self._archive.addfile(about, io.BytesIO(content))

    def _add_history(self, folder: Path, name: str) -> None:
        # Before the repository: a version that moves from one to the other is
        # then in both, which the server sorts out, and not in neither.
        self._add_database(folder / "journal.sqlite3", f"{name}/journal.sqlite3")
        repository = folder / "notes.git"
        if not repository.is_dir():
            self.problems.append(f"{repository} is not there")
            return
        reason = ""
        for _ in range(_TRIES):
            try:
                oldest = _content(repository / "shallow")
                self._add_repository(repository, f"{name}/notes.git")
                # Clearing out old versions during the copy takes files away that
                # an older `shallow` still asks for.
                if _content(repository / "shallow") == oldest:
                    return
                reason = "old versions were being cleared out"
            except _ChangingError:
                reason = "it was changing"
            except OSError as exc:
                reason = f"{exc.filename or repository}: {exc.strerror}"
        self.problems.append(f"{repository}, whole: {reason}")

    def _add_repository(self, folder: Path, name: str) -> None:
        """What names the versions first, then the versions: whatever is named is
        there by then. In an archive the last of two files with a name counts, so
        a second try replaces the first."""
        versions = folder / "objects"
        for part, but in ((folder, {versions}), (versions, set[Path]())):
            unread: list[str] = []
            for file in _files(part, but, unread):
                if file.suffix != ".lock" and not file.name.startswith(_NOT_KEPT):
                    inside = file.relative_to(folder).as_posix()
                    self._add_file(file, f"{name}/{inside}")
            if unread:
                raise OSError(errno.EIO, unread[0], str(part))


def _state(file: os.stat_result) -> tuple[int, int, int]:
    return file.st_ino, file.st_size, file.st_mtime_ns


def _content(file: Path) -> bytes:
    try:
        return file.read_bytes()
    except FileNotFoundError:
        return b""


def _vaults(settings: Settings, problems: list[str]) -> list[VaultConfig]:
    """Those of the settings and those made in the app. A removed one too, while
    its folder is there: it can still be restored in the app."""
    configs = settings.vault_configs()
    if not settings.auth_db_path.exists():
        return configs
    uri = f"{settings.auth_db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        names = live_runtime_names(db)
        removed = [vault.name for vault in list_removed(db)]
    base = settings.cerebrum_vaults_dir
    if base is None:
        problems += [
            f"the vault {name}: CEREBRUM_VAULTS_DIR is not set" for name in names
        ]
        return configs
    names += [name for name in removed if (base / name).is_dir()]
    taken = {config.name for config in configs}
    return configs + [
        runtime_config(settings, base, name) for name in names if name not in taken
    ]


def _files(folder: Path, but: set[Path], problems: list[str]) -> Iterator[Path]:
    """Every file, link and folder in `folder`, except those in `but`."""

    def unreadable(exc: OSError) -> None:
        problems.append(f"{exc.filename}: {exc.strerror}")

    for above, folders, files in os.walk(folder, onerror=unreadable):
        here = Path(above)
        folders[:] = [name for name in folders if here / name not in but]
        yield from (here / name for name in folders)
        yield from (here / name for name in files if here / name not in but)


def back_up(settings: Settings, target: BinaryIO) -> list[str]:
    """Write the archive to `target`, and say what is missing in it."""
    # A stream, as standard output can't go back.
    with tarfile.open(fileobj=target, mode="w|gz") as archive:
        backup = Backup(settings, archive)
        backup.write()
    return backup.problems


def main() -> int:
    if sys.stdout.isatty():
        sys.stderr.write(
            "This writes an archive. Send it to a file: "
            "python -m cerebrum.backup > cerebrum.tar.gz\n"
        )
        return 2
    problems = back_up(get_settings(), sys.stdout.buffer)
    for problem in problems:
        sys.stderr.write(f"Not in the backup: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
