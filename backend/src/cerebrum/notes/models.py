from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class NoteMeta(BaseModel):
    path: str
    title: str
    tags: list[str]
    created: datetime | None
    updated: datetime | None


class SearchHit(NoteMeta):
    """A search result: the note's metadata and its frontmatter
    `description`, which tells an agent which hit to open."""

    description: str | None


class Note(NoteMeta):
    content: str
    # The sha256 of the file's raw bytes as they are on disk. A client
    # sends it back with a save so a file that changed since it loaded
    # the note is refused rather than overwritten.
    version: str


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
