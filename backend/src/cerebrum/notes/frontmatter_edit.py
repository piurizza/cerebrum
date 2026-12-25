"""Changing a few frontmatter keys in a note's text, leaving every other
character alone. Writing the block back through a YAML dumper would drop
comments and change quoting, list style and spacing on every save.

An edit is made on the text but trusted only after parsing the result
(`edit_note_source`): anything but the intended change is given up, and the
caller writes the block the plain way instead."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple

import frontmatter
import yaml
from frontmatter.default_handlers import YAMLHandler

# Wider than any line, so the YAML dumper never folds a long value in two.
# An int, not infinity: a C dumper takes nothing else.
NEVER_FOLD = 2**31 - 1


class _CannotEditError(Exception):
    """The block has a shape these edits don't handle."""


class _Parts(NamedTuple):
    """A note's text in three: up to and including the opening `---` line,
    the YAML, and the rest from the closing `---` line on."""

    opening: str
    block: str
    closing: str
    after: str


def edit_note_source(
    source: str,
    metadata: Mapping[str, object],
    changes: Mapping[str, str],
    body: str,
) -> str | None:
    """`source` (LF line endings, no byte order mark) with the frontmatter
    keys in `changes` set and its text replaced by `body`, or None when that
    can't be done safely. `metadata` is what `source` parses to.

    `body` is the text without the blank space around it, as
    python-frontmatter returns it; that space stays as it was. The result
    always ends with a newline, so text appended later can't join the
    closing `---`."""
    try:
        parts = _split(source)
        block = _edit_block(parts.block, metadata, changes)
        after = _replace_body(parts.after, body)
        if not (block or parts.opening):
            edited = after
        else:
            edited = f"{parts.opening or '---\n'}{block}{parts.closing or '---\n'}"
            # A blank line between a block made here and the text.
            gap = "\n" if not parts.opening and after[:1] not in ("", "\n") else ""
            edited = f"{edited}{gap}{after}"
        if not edited.endswith("\n"):
            edited += "\n"
        post = frontmatter.loads(edited)
        intended = {**metadata, **changes}
        if post.metadata != intended or post.content != body:
            return None
    except (_CannotEditError, yaml.YAMLError, ValueError, TypeError, RecursionError):
        return None
    return edited


def _split(source: str) -> _Parts:
    """Finds the block as python-frontmatter does: same detection, same
    boundary pattern, on the text without the blank space around it."""
    start = len(source) - len(source.lstrip())
    text = source.strip()
    handler = frontmatter.detect_format(text, frontmatter.handlers)
    if handler is None:
        return _Parts("", "", "", source)
    if not isinstance(handler, YAMLHandler):
        raise _CannotEditError("not YAML")
    boundaries = handler.FM_BOUNDARY.finditer(text)
    next(boundaries)  # the opening one, which detection matched
    closing = next(boundaries, None)
    if closing is None:
        # python-frontmatter reads a lone opening boundary as body text.
        return _Parts("", "", "", source)
    # A boundary's match can run on over blank lines, so each line's end is
    # looked up. The closing line may be the last, with no newline.
    block_start = source.index("\n", start) + 1
    closing_start = start + closing.start()
    closing_end = source.find("\n", closing_start) + 1 or len(source)
    closing_line = source[closing_start:closing_end]
    if not closing_line.endswith("\n"):
        closing_line += "\n"
    return _Parts(
        source[:block_start],
        source[block_start:closing_start],
        closing_line,
        source[closing_end:],
    )


def _replace_body(after: str, body: str) -> str:
    stripped = after.strip()
    if stripped == body:
        return after
    if not stripped:
        return f"{after}{body}"
    lead = len(after) - len(after.lstrip())
    return f"{after[:lead]}{body}{after[len(after.rstrip()) :]}"


def _edit_block(
    block: str, metadata: Mapping[str, object], changes: Mapping[str, str]
) -> str:
    root = yaml.compose(block, Loader=yaml.SafeLoader)
    if root is None:  # empty, or only comments
        entries: list[tuple[yaml.Node, yaml.Node]] = []
    elif isinstance(root, yaml.MappingNode) and not root.flow_style:
        entries = root.value
    else:
        raise _CannotEditError("not a block mapping")

    replacements: list[tuple[int, int, str]] = []
    added = ""
    # A key keeps the column of the others, which can all be indented.
    indent = " " * root.start_mark.column if root is not None else ""
    for key, value in changes.items():
        found = [node for name, node in entries if name.value == key]
        if len(found) > 1:
            raise _CannotEditError(f"{key} appears twice")
        if found:
            replacements.append(_replacement(found[0], value))
        elif key in metadata:
            # From a merge key (`<<`), or written in a way not seen here.
            raise _CannotEditError(f"{key} has no line of its own")
        else:
            added += f"{indent}{key}: {_scalar(value)}\n"

    for start, end, text in sorted(replacements, reverse=True):
        block = f"{block[:start]}{text}{block[end:]}"
    return f"{block}{added}"


def _replacement(node: yaml.Node, value: str) -> tuple[int, int, str]:
    """Where `node`'s value is in the block, and the text to put there. What
    follows it on the line, such as a comment, stays."""
    start, end = node.start_mark, node.end_mark
    if not isinstance(node, yaml.ScalarNode) or start.line != end.line:
        raise _CannotEditError("not a value on one line")
    if start.index == end.index:  # `key:` with no value
        return start.index, end.index, f" {_scalar(value)}"
    return start.index, end.index, _scalar(value)


def _scalar(value: str) -> str:
    """`value` as the YAML dumper writes it after `key: `."""
    line = yaml.safe_dump({"k": value}, allow_unicode=True, width=NEVER_FOLD)
    text = line.removeprefix("k: ").removesuffix("\n")
    if "\n" in text:
        raise _CannotEditError("a value over several lines")
    return text
