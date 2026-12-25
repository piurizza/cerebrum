"""The git repository that holds a vault's history, driven through the `git`
program. It is bare and never looks at the vault: commits are made from the
bytes the journal kept."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_BRANCH = "refs/heads/main"
_JOURNAL = "Cerebrum-Journal"
_TIMEOUT_SECONDS = 600
# For what a caller waits for.
_READ_TIMEOUT_SECONDS = 20


class HistoryError(Exception):
    """git is missing or failed."""


@dataclass(frozen=True)
class Commit:
    """`notes` holds each note's new bytes, None for one that is gone."""

    subject: str
    account: str | None
    channel: str
    action: str
    at: int
    notes: Mapping[str, bytes | None]


@dataclass(frozen=True)
class Logged:
    """A commit read back. `notes` holds what git says of each path: `A` for
    added, `M` for modified, `D` for deleted."""

    id: str
    at: int
    account: str | None
    channel: str
    action: str
    notes: Sequence[tuple[str, str]]


def blob_id(content: bytes) -> str:
    """The name git gives a file with this content."""
    return hashlib.sha1(
        b"blob %d\0" % len(content) + content, usedforsecurity=False
    ).hexdigest()


class Repository:
    """One process uses it at a time, and one thread writes."""

    def __init__(self, folder: Path) -> None:
        git = shutil.which("git")
        if git is None:
            raise HistoryError("the git program is not installed")
        self._git = git
        self._folder = folder
        if not (folder / "HEAD").is_file():
            # `--template=` leaves out the sample hooks.
            self._run(
                *("init", "--bare", "--quiet", "--template=", "--object-format=sha1"),
                "--initial-branch=main",
            )
        # What a killed git left behind, which would stop every later one.
        for lock in folder.rglob("*.lock"):
            lock.unlink(missing_ok=True)

    def _run(
        self, *args: str, data: bytes | None = None, timeout: int = _TIMEOUT_SECONDS
    ) -> bytes:
        # Nothing of the server's or the user's own git settings.
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self._folder),
            "LC_ALL": "C",
            "GIT_DIR": str(self._folder),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
        }
        try:
            done = subprocess.run(  # noqa: S603 -- fixed program, no shell
                # Without the second, a power cut can leave an empty object.
                [
                    self._git,
                    *("-c", "gc.autoDetach=false", "-c", "core.fsync=committed"),
                    *args,
                ],
                input=b"" if data is None else data,
                capture_output=True,
                env=env,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HistoryError(f"git {args[0]} did not run: {exc}") from exc
        if done.returncode != 0:
            reason = done.stderr.decode(errors="replace").strip()[-500:]
            raise HistoryError(f"git {args[0]} failed: {reason}")
        return done.stdout

    def is_empty(self) -> bool:
        return not self._run("for-each-ref", _BRANCH)

    def notes(self) -> dict[str, str]:
        """Every note in the newest commit, with its content's name."""
        if self.is_empty():
            return {}
        listing = self._run("ls-tree", "-r", "-z", _BRANCH)
        notes: dict[str, str] = {}
        for line in filter(None, listing.split(b"\0")):
            about, path = line.split(b"\t", 1)
            notes[os.fsdecode(path)] = about.split()[2].decode()
        return notes

    def last_entry(self, journal_id: str) -> int:
        """The number of the last entry of that journal in a commit, 0 for
        none."""
        if self.is_empty():
            return 0
        trailer = self._run(
            *("log", "-1", _BRANCH),
            f"--format=%(trailers:key={_JOURNAL},valueonly)",
        )
        journal, _, last = trailer.decode().strip().partition(" ")
        return int(last) if journal == journal_id and last.isdecimal() else 0

    def _shallow(self) -> Path:
        return self._folder / "shallow"

    def first_kept(self) -> str | None:
        """The commit that `forget_before` cut at, None when it never did."""
        try:
            return self._shallow().read_text().strip() or None
        except FileNotFoundError:
            return None

    def has(self, commit: str) -> bool:
        """Whether `commit` is one of the branch's."""
        found = self._run("cat-file", "--batch-check", data=f"{commit}\n".encode())
        if not found.startswith(f"{commit} commit ".encode()):
            return False
        return self._run("merge-base", commit, _BRANCH).decode().strip() == commit

    def log(self, after: str | None) -> list[Logged]:
        """The commits after `after`, all without it, the oldest first."""
        trailers = "%x00".join(
            f"%(trailers:key=Cerebrum-{key},valueonly,separator=)"
            for key in ("Account", "Channel", "Action")
        )
        output = self._run(
            *("log", "--reverse", "--raw", "--no-renames", "--no-abbrev", "-z"),
            f"--format=commit %H %ct%x00{trailers}%x00",
            _BRANCH if after is None else f"{after}..{_BRANCH}",
        )
        fields = iter(output.split(b"\0"))
        logged: list[Logged] = []
        notes: list[tuple[str, str]] = []
        for field in fields:
            about = field.strip(b"\n").decode()
            if about.startswith("commit "):
                _, name, at = about.split()
                account, channel, action = (next(fields).decode() for _ in range(3))
                notes = []
                logged.append(
                    Logged(name, int(at), account or None, channel, action, notes)
                )
            elif about:
                notes.append((about[-1], os.fsdecode(next(fields))))
        return logged

    def read(self, commit: str, path: str) -> bytes | None:
        """The note at `path` as `commit` left it, None when there is none."""
        found = self._run(
            *("cat-file", "--batch", "-z"),
            data=f"{commit}:".encode() + os.fsencode(path) + b"\0",
            timeout=_READ_TIMEOUT_SECONDS,
        )
        # Anything else repeats the path, which can hold a line break.
        about = re.match(rb"[0-9a-f]{40} blob ([0-9]+)\n", found)
        if about is None:
            return None
        return found[about.end() : about.end() + int(about[1])]

    def add(self, commits: Sequence[Commit], entry: tuple[str, int]) -> None:
        """Add `commits`, all of them or none. `entry` is the journal and the
        number of the last entry they hold."""
        stream = bytearray()
        for commit in commits:
            is_last = commit is commits[-1]
            who = commit.account or "outside"
            message = _message(commit, entry if is_last else None)
            stream += (
                f"commit {_BRANCH}\n"
                f"author {who} <{who}@cerebrum.invalid> {commit.at} +0000\n"
                f"committer Cerebrum <cerebrum@cerebrum.invalid> {commit.at} +0000\n"
            ).encode()
            stream += _data(message.encode(errors="replace"))
            if commit is commits[0] and not self.is_empty():
                stream += f"from {_BRANCH}^0\n".encode()
            # Removals first: a folder can take the name of a note.
            for path, content in commit.notes.items():
                if content is None:
                    stream += b"D " + _quoted(path) + b"\n"
            for path, content in commit.notes.items():
                if content is not None:
                    stream += b"M 100644 inline " + _quoted(path) + b"\n"
                    stream += _data(content)
            stream += b"\n"
        stream += b"done\n"
        self._run("fast-import", "--quiet", "--done", data=bytes(stream))

    def tidy(self) -> None:
        """Pack loose files when there are many."""
        self._run("-c", "gc.auto=1000", "gc", "--auto", "--quiet")

    def forget_before(self, moment: int) -> bool:
        """Drop the versions that were replaced before `moment`, and say
        whether there were any. The newest commit up to then becomes the
        first: it holds every note as it was at that moment. Later commits
        keep their names."""
        # There while versions are cut off but not yet removed.
        unfinished = self._folder / "cerebrum-unfinished"
        first = self._first_to_keep(moment)
        if first is not None:
            unfinished.touch()
            new = self._folder / "shallow.new"
            new.write_text(f"{first}\n")
            new.replace(self._shallow())
        if not unfinished.exists():
            return False
        self._run("reflog", "expire", "--expire=now", "--all")
        self._run("gc", "--quiet", "--prune=now")
        unfinished.unlink()
        return True

    def _first_to_keep(self, moment: int) -> str | None:
        """The commit that `forget_before` cuts at, None when it is the first
        already. Read from the oldest on: after a save under a clock that was
        behind, everything newer still stays."""
        if self.is_empty():
            return None
        old: list[str] = []
        log = self._run("log", "--reverse", "--format=%H %ct", _BRANCH)
        for line in log.decode().splitlines():
            name, at = line.split()
            if int(at) > moment:
                break
            old.append(name)
        return old[-1] if len(old) > 1 else None


def _message(commit: Commit, entry: tuple[str, int] | None) -> str:
    # One line, whatever is in a file's name.
    subject = "".join(c if c.isprintable() else "?" for c in commit.subject)
    lines = [
        subject,
        "",
        f"Cerebrum-Action: {commit.action}",
        f"Cerebrum-Channel: {commit.channel}",
    ]
    if commit.account is not None:
        lines.append(f"Cerebrum-Account: {commit.account}")
    if entry is not None:
        lines.append(f"{_JOURNAL}: {entry[0]} {entry[1]}")
    return "\n".join(lines) + "\n"


def _data(content: bytes) -> bytes:
    return b"data %d\n" % len(content) + content + b"\n"


def _quoted(path: str) -> bytes:
    raw = os.fsencode(path)
    raw = raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"').replace(b"\n", b"\\n")
    return b'"' + raw + b'"'
