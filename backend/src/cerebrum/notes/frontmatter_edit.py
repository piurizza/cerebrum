"""Changing a few frontmatter keys in a note's text, leaving every other
character alone. Writing the block back through a YAML dumper would drop
comments and change quoting, list style and spacing on every save.

An edit is made on the text but trusted only after parsing the result
(`edit_note_source`): anything but the intended change is given up, and the
caller writes the block the plain way instead."""

from __future__ import annotations

from collections.abc import Mapping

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


class _CannotEditError(Exception):
    """The block has a shape these edits don't handle."""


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
        intended = {**metadata, **changes}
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
    block: str, metadata: Mapping[str, object], changes: Mapping[str, str]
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
