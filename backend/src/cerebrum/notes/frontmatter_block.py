"""Finding a note's frontmatter: a block between `---` lines at the top that
holds YAML keys. Everything that reads or edits a note asks here, so the
block one part of the app skips is the block another part parses.

python-frontmatter alone takes more for frontmatter: any leading block, even
a line of text between two rules, and a note that starts with `{` as JSON.
A save would then drop that text or turn it into something else."""

from __future__ import annotations

import re
from typing import NamedTuple

import frontmatter
import yaml
from frontmatter.default_handlers import YAMLHandler

_YAML = YAMLHandler()

# What a block that can't be read raises. Not only YAML errors: a date such
# as 2026-02-30 is a ValueError, a key that is a number a TypeError, and a
# tagged value (`!!int ""`, `!!bool x`) can be any of the others.
BLOCK_ERRORS = (
    yaml.YAMLError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RecursionError,
)

# A line that looks like `key: value`, whatever its indentation; not one that
# is a comment, a list item or a quotation.
_KEY_LINE = re.compile(r"^[ \t]*[^\s#>*-].*?:(?:\s|$)", re.MULTILINE)


# A line that holds more than a comment.
_CONTENT_LINE = re.compile(r"^[ \t]*[^\s#]", re.MULTILINE)


class _Boundaries(NamedTuple):
    """Where a block that may be frontmatter is in a note's text: the YAML's
    start, the closing `---` line's start, and the start of what follows that
    line."""

    block_start: int
    closing_start: int
    closing_end: int


class Frontmatter(NamedTuple):
    """A note's text cut in four, which joined give it back: up to and
    including the opening `---` line, the YAML, the closing `---` line, and
    the rest; and the keys the YAML holds."""

    opening: str
    block: str
    closing: str
    after: str
    metadata: dict[str, object]


def find_frontmatter(source: str) -> Frontmatter | None:
    """The frontmatter of `source` (LF line endings), None without any. Blank
    lines may come before it, as python-frontmatter allows.

    A block that holds text, a list or a number is not frontmatter but the
    start of the note's text. One that isn't valid YAML raises one of
    `BLOCK_ERRORS` when it has a line that looks like a key, so was meant to
    be frontmatter; else it is text too (`**bold**`, `> a quote`)."""
    found = _find_boundaries(source)
    if found is None:
        return None
    block = source[found.block_start : found.closing_start]
    try:
        metadata = _YAML.load(block)
    except BLOCK_ERRORS:
        if _KEY_LINE.search(block):
            raise
        return None
    if metadata is None and _CONTENT_LINE.search(block):
        return None  # a lone `~` or `null`
    if metadata is not None and not isinstance(metadata, dict):
        return None
    return Frontmatter(
        opening=source[: found.block_start],
        block=block,
        closing=source[found.closing_start : found.closing_end],
        after=source[found.closing_end :],
        metadata=metadata or {},
    )


def _find_boundaries(source: str) -> _Boundaries | None:
    start = len(source) - len(source.lstrip())
    text = source.strip()
    if not _YAML.detect(text):
        return None
    lines = _YAML.FM_BOUNDARY.finditer(text)
    next(lines)  # the opening one, which detection matched
    closing = next(lines, None)
    if closing is None:
        return None
    # A boundary's match can run on over blank lines, so each line's end is
    # looked up. The closing line may be the last, with no newline.
    closing_start = start + closing.start()
    return _Boundaries(
        block_start=source.index("\n", start) + 1,
        closing_start=closing_start,
        closing_end=source.find("\n", closing_start) + 1 or len(source),
    )


def load_note(raw_content: str) -> tuple[frontmatter.Post, int]:
    """The note's keys and its text (without the blank space around it), and
    the 1-based line of the file its text starts on: 1 without frontmatter.
    Raises what `find_frontmatter` does."""
    source = raw_content.replace("\r\n", "\n")
    found = find_frontmatter(source)
    if found is None:
        return frontmatter.Post(source.strip()), 1
    post = frontmatter.Post(found.after.strip(), _YAML, **found.metadata)
    return post, _line_after(found.opening + found.block)


def first_body_line(raw_content: str) -> int:
    """The line `load_note` gives; for a block that can't be parsed, the one
    after it."""
    source = raw_content.replace("\r\n", "\n")
    try:
        found = find_frontmatter(source)
    except BLOCK_ERRORS:
        bounds = _find_boundaries(source)
        return 1 if bounds is None else _line_after(source[: bounds.closing_start])
    return 1 if found is None else _line_after(found.opening + found.block)


def _line_after(before_closing: str) -> int:
    return before_closing.count("\n") + 2
