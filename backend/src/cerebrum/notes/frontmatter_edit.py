"""Changing a few frontmatter keys in a note's text, leaving every other
character alone. Writing the block back through a YAML dumper would drop
comments and change quoting, list style and spacing on every save.

An edit is made on the text but trusted only after parsing the result
(`edit_note_source`): anything but the intended change is given up, and the
caller writes the block the plain way instead."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

import yaml

from cerebrum.notes.frontmatter_block import (
    BLOCK_ERRORS,
    Frontmatter,
    find_frontmatter,
    load_note,
)

# Wider than any line, so the YAML dumper never folds a long value in two.
# An int, not infinity: a C dumper takes nothing else.
NEVER_FOLD = 2**31 - 1


type Scalar = str | int | float | date


class _CannotEditError(Exception):
    """The block has a shape these edits don't handle."""


def edit_note_source(
    source: str,
    metadata: Mapping[str, object],
    changes: Mapping[str, Scalar | None],
    body: str,
) -> str | None:
    """`source` (LF line endings, no byte order mark) with the frontmatter
    keys in `changes` set (one with None is taken out) and its text replaced by
    `body`, or None when that can't be done safely. `metadata` is what
    `source` parses to.

    `body` is the text without the blank space around it, as
    python-frontmatter returns it; that space stays as it was. The result
    always ends with a newline, so text appended later can't join the
    closing `---`."""
    try:
        parts = find_frontmatter(source) or Frontmatter("", "", "", source, {})
        block = _edit_block(parts.block, metadata, changes)
        after = _replace_body(parts.after, body)
        if not (block or parts.opening):
            edited = after
        else:
            edited = f"{parts.opening or '---\n'}{block}{parts.closing or '---\n'}"
            if not edited.endswith("\n"):
                edited += "\n"
            # A blank line between a block made here and the text.
            gap = "\n" if not parts.opening and after[:1] not in ("", "\n") else ""
            edited = f"{edited}{gap}{after}"
        if not edited.endswith("\n"):
            edited += "\n"
        post, _ = load_note(edited)
        intended = {
            key: value
            for key, value in {**metadata, **changes}.items()
            if key not in changes or value is not None
        }
        if post.metadata != intended or post.content != body:
            return None
    except (_CannotEditError, *BLOCK_ERRORS):
        return None
    return edited


def _replace_body(after: str, body: str) -> str:
    stripped = after.strip()
    if stripped == body:
        return after
    if not stripped:
        return f"{after}{body}"
    lead = len(after) - len(after.lstrip())
    return f"{after[:lead]}{body}{after[len(after.rstrip()) :]}"


def _edit_block(
    block: str, metadata: Mapping[str, object], changes: Mapping[str, Scalar | None]
) -> str:
    if not changes:  # a rewritten link only: the block stays as it is
        return block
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
        # A key YAML reads as a number or a day is written as text all the same.
        found = [(name, node) for name, node in entries if name.value == str(key)]
        if len(found) > 1:
            raise _CannotEditError(f"{key} appears twice")
        if found:
            replacements.append(_replacement(block, *found[0], value))
        elif key in metadata:
            # From a merge key (`<<`), or written in a way not seen here.
            raise _CannotEditError(f"{key} has no line of its own")
        elif value is not None:
            added += f"{indent}{_line(key, value)}"

    for start, end, text in sorted(replacements, reverse=True):
        block = f"{block[:start]}{text}{block[end:]}"
    return f"{block}{added}"


def _replacement(
    block: str, name: yaml.Node, node: yaml.Node, value: Scalar | None
) -> tuple[int, int, str]:
    """The part of the block to replace so that `name` has `value`, or is gone
    with None, and the text to put there. What follows the old value on its
    line, such as a comment, stays with a new one."""
    end = _content_end(node)
    if end < name.end_mark.index:
        raise _CannotEditError("an alias of a value elsewhere")
    if value is None:
        start = block.rfind("\n", 0, name.start_mark.index) + 1
        if block[start : name.start_mark.index].strip():
            raise _CannotEditError("a key that doesn't start its line")
        if not _ends_a_line(block, end):
            end = block.find("\n", end) + 1 or len(block)
        return start, end, ""
    text = _line(name.value, value).removesuffix("\n")
    text = text[text.index(": ") + 1 :]
    if _ends_a_line(block, end):  # a text under `|`, which has its line break
        text += "\n"
    colon = block.index(":", name.end_mark.index)
    if isinstance(node, yaml.ScalarNode) and node.style not in ("|", ">"):
        # The space before the value stays too.
        start = max(node.start_mark.index, colon + 1)
        return start, end, text if start == colon + 1 else text[1:]
    return colon + 1, end, text


def _ends_a_line(block: str, end: int) -> bool:
    return end > 0 and block[end - 1] == "\n"


def _content_end(node: yaml.Node) -> int:
    """Where the text of a value ends. A list or mapping written over several
    lines ends for YAML at the next key, after any comment there."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        return _content_end(last[1] if isinstance(last, tuple) else last)
    return int(node.end_mark.index)


def _line(key: str, value: Scalar) -> str:
    """`key: value` as the YAML dumper writes it, on one line."""
    line = yaml.safe_dump({key: value}, allow_unicode=True, width=NEVER_FOLD)
    if line.count("\n") > 1:
        # Only in double quotes does a line break fit on one line.
        quoted = yaml.safe_dump(value, default_style='"', width=NEVER_FOLD)
        line = f"{key}: {quoted}"
    if line.count("\n") != 1:
        raise _CannotEditError("a value over several lines")
    return line
