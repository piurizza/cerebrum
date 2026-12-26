"""Notes as the tools list them: nothing empty, and nothing said twice. Every
field costs the agent tokens, once for each note."""

from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath
from typing import Any

from cerebrum.index.paging import NotePage
from cerebrum.notes.models import NoteMeta

# The output schema of the tools that list notes: what a note has differs.
NOTE_LIST = {"type": "object"}


def named(note: NoteMeta) -> dict[str, Any]:
    """The path, and the title where the file's name doesn't say it already."""
    said: dict[str, Any] = {"path": note.path}
    if _words(note.title) != _words(PurePosixPath(note.path).stem):
        said["title"] = note.title
    return said


def note_list(page: NotePage) -> dict[str, Any]:
    """A page of notes; `next_cursor` only where there are more."""
    listed: dict[str, Any] = {
        "notes": [_with_details(note) for note in page.notes],
        "total": page.total,
    }
    if page.next_cursor is not None:
        listed["next_cursor"] = page.next_cursor
    return listed


def _with_details(note: NoteMeta) -> dict[str, Any]:
    details = note.model_dump(mode="json", include={"tags", "created", "updated"})
    return named(note) | {key: value for key, value in details.items() if value}


def _words(text: str) -> list[str]:
    return re.split(r"[\s_-]+", unicodedata.normalize("NFC", text).casefold())
