from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class NoteMeta(BaseModel):
    path: str
    title: str
    tags: list[str]
    created: datetime | None
    updated: datetime | None


SearchMatch = Literal["all", "some", "meaning"]


class SearchHit(NoteMeta):
    """A search result: the note's metadata and its frontmatter
    `description`, which tells an agent which hit to open."""

    description: str | None
    # The rest is for a search with words; a listing by tag has none.
    # Higher is better. It compares hits of one answer with the same `match`,
    # not those of two vaults, queries or modes.
    score: float | None = None
    # Whether the note has all of the words, some, or was found by meaning.
    match: SearchMatch | None = None
    # The text of the note around the words, None without them there.
    snippet: str | None = None
    # The note's own `superseded_by`: what to read instead. Such a note comes
    # after all others.
    superseded_by: str | None = None


class Note(NoteMeta):
    content: str
    # Why the note's frontmatter can't be read, None when it can. Until it is
    # repaired the title is the file's name and there are no tags or dates.
    problem: str | None = None
    # The sha256 of the file's raw bytes as they are on disk. A client
    # sends it back with a save so a file that changed since it loaded
    # the note is refused rather than overwritten.
    version: str


class NoteProblem(BaseModel):
    """A file whose frontmatter, or text, can't be read as it should."""

    path: str
    error: str
    first_seen: datetime


class NoteProblems(BaseModel):
    """`notes` holds at most the number asked for; `total` counts all."""

    total: int
    notes: list[NoteProblem]


class TrashedNote(BaseModel):
    # Where the deleted note is now, `.trash/<time>/<original path>`.
    path: str
    original_path: str
    deleted_at: datetime


class TrashedNotes(BaseModel):
    """`notes` holds at most the number asked for; `total` counts all."""

    total: int
    notes: list[TrashedNote]
    # Days a deleted note is kept. 0 means a delete is final.
    retention_days: int


class ParsedLink(BaseModel):
    target_path: str
    link_text: str | None


class ParsedWikilink(BaseModel):
    """A `[[wikilink]]` to a note, as written -- resolved when read, since
    what it points at depends on the rest of the vault."""

    target: str
    link_text: str | None


class ParsedTask(BaseModel):
    line: int
    checked: bool
    text: str
    # `[/]`, which the Obsidian Tasks plugin and others use: begun, not done.
    in_progress: bool = False
    # The text of the nearest heading above, None before the first.
    heading: str | None = None
    # How many columns the line is indented, a tab reaching the next multiple
    # of four.
    indent: int = 0


class ParsedNote(BaseModel):
    path: str
    # The text this was parsed from, with LF line endings and no byte order
    # mark: a save edits it rather than writing the note anew.
    source: str
    title: str
    tags: list[str]
    created: datetime | None
    updated: datetime | None
    body: str
    # The frontmatter `description`, when it is a string. Read for search;
    # the key stays in `metadata`, so a save writes it back as it was.
    description: str | None = None
    links: list[ParsedLink]
    tasks: list[ParsedTask]
    wikilinks: list[ParsedWikilink] = Field(default_factory=list)
    # The whole frontmatter as it was read, in the file's order. A save
    # writes it back and changes only what Cerebrum manages (`render_note`),
    # so `tags` in another shape than a list, and any key Cerebrum doesn't
    # know (Obsidian's `aliases`, custom properties), stay as they were.
    metadata: dict[str, object] = Field(default_factory=dict)
    # Whether `title` came from the file's frontmatter rather than the
    # file-name fallback. A note without a `title` key keeps having none,
    # so its displayed title keeps following the file name.
    title_in_frontmatter: bool = True
