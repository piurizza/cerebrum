"""Another name for a tag, in every note that has it."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import yaml

from cerebrum.index.search_query import normalize_tag
from cerebrum.notes.frontmatter_block import (
    BLOCK_ERRORS,
    find_frontmatter,
    load_note,
)
from cerebrum.notes.frontmatter_edit import NEVER_FOLD, content_end
from cerebrum.notes.parser import (
    parse_note,
    render_note,
    with_metadata,
)
from cerebrum.notes.service import NoteNotFoundError, edit_note_text, normalize_newlines

logger = logging.getLogger(__name__)

MAX_TAG = 200


def clean_tag(tag: str) -> str:
    """A tag as it is written in a note: without the `#` it is searched with
    and without a `/` around it. Raises ValueError for one that can't be."""
    tag = tag.strip().removeprefix("#").strip().strip("/").strip()
    if not tag:
        raise ValueError("A tag needs a name")
    if len(tag) > MAX_TAG:
        raise ValueError(f"A tag can be at most {MAX_TAG} characters long")
    if any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in tag):
        raise ValueError("A tag must be one line of text")
    if '"' in tag:
        raise ValueError("A tag can't contain \", as no search could name it")
    if any(not part.strip() for part in tag.split("/")):
        raise ValueError("A tag can't have an empty part between two /")
    return tag


def rename_tag(
    vault_root: Path, paths: Iterable[str], old: str, new: str
) -> Iterator[tuple[str, bool]]:
    """In the notes at `paths`, `old` and the tags under it become `new` and
    the tags under that. Gives each note changed with True, and with False each
    that couldn't be. Like a rewritten link this is no save: the rest stays byte
    for byte, but for the date in an `updated` that is there."""

    def change(text: str) -> str | None:
        source = normalize_newlines(text)
        renamed = _renamed(source, old, new)
        if renamed is None:
            return None
        crlf = text.count("\r\n")
        return renamed.replace("\n", "\r\n") if crlf * 2 > text.count("\n") else renamed

    for path in paths:
        changed = False

        def tried(text: str) -> str | None:
            nonlocal changed
            result = change(text)
            changed = result is not None
            return result

        try:
            edit_note_text(vault_root, path, tried)
        except NoteNotFoundError:
            continue  # deleted or moved meanwhile
        except Exception:  # noqa: BLE001 -- one bad note must not stop the others
            logger.exception("Can't rename a tag in %s", path)
            yield path, False
            continue
        if changed:
            yield path, True


def _renamed(source: str, old: str, new: str) -> str | None:
    """The note's text with the tag renamed, None when it doesn't have it."""
    parsed = parse_note("", source)
    tags = parsed.metadata.get("tags")
    if not isinstance(tags, list):
        return None
    names = [_new_name(tag, old, new) for tag in tags]
    if not any(names):
        return None
    metadata = {**parsed.metadata, "tags": _once_each(tags, names)}
    if metadata["tags"] == tags:
        return None  # written like this already
    edited = _in_place(source, names, metadata)
    if edited is None:
        edited = with_metadata(source, metadata)
    if "updated" not in metadata:
        return edited
    result = parse_note("", edited)
    result.updated = datetime.now(UTC)
    return render_note(result)


def _new_name(tag: object, old: str, new: str) -> str | None:
    parts, new_parts = (normalize_tag(name).split("/") for name in (old, new))
    written = normalize_tag(str(tag)).split("/")
    if written[: len(parts)] != parts:
        return None
    # From `a` to `a/b`, what is under `a/b` is in its place already.
    if len(new_parts) > len(parts) and written[: len(new_parts)] == new_parts:
        return None
    under = str(tag).strip().removeprefix("#").strip().strip("/").split("/")
    return "/".join([new, *under[len(parts) :]])


def _once_each(tags: list[object], names: list[str | None]) -> list[object]:
    """The tags with their new names, without one that is there already."""
    kept = [
        tag if name is None else name for tag, name in zip(tags, names, strict=True)
    ]
    others = {
        normalize_tag(str(tag))
        for tag, name in zip(tags, names, strict=True)
        if name is None
    }
    result: list[object] = []
    for tag, name in zip(kept, names, strict=True):
        if name is not None:
            if normalize_tag(name) in others:
                continue
            others.add(normalize_tag(name))
        result.append(tag)
    return result


def _in_place(
    source: str, names: list[str | None], metadata: dict[str, object]
) -> str | None:
    """`source` with only the changed tags written anew, or the list when one
    goes. None when the result isn't what `metadata` says."""
    found = find_frontmatter(source)
    if found is None:
        return None
    try:
        block = _edit_block(found.block, names, metadata["tags"])
        if block is None:
            return None
        edited = f"{found.opening}{block}{found.closing}{found.after}"
        before, after = load_note(source)[0], load_note(edited)[0]
    except BLOCK_ERRORS:
        return None
    as_meant = after.metadata == metadata and after.content == before.content
    return edited if as_meant else None


def _edit_block(block: str, names: list[str | None], tags: object) -> str | None:
    root = yaml.compose(block, Loader=yaml.SafeLoader)
    entries = root.value if isinstance(root, yaml.MappingNode) else []
    entry = next((pair for pair in entries if pair[0].value == "tags"), None)
    if entry is None or not isinstance(entry[1], yaml.SequenceNode):
        return None
    key, node = entry
    if isinstance(tags, list) and len(tags) < len(names):
        start = block.index(":", key.end_mark.index) + 1
        return f"{block[:start]} {_flow(tags)}{block[content_end(node) :]}"
    for item, name in reversed(list(zip(node.value, names, strict=True))):
        if name is not None:
            start, end = item.start_mark.index, item.end_mark.index
            block = f"{block[:start]}{_flow([name])[1:-1]}{block[end:]}"
    return block


def _flow(values: list[object]) -> str:
    """`[a, b]`, each quoted where YAML needs it."""
    text = yaml.safe_dump(
        values, default_flow_style=True, allow_unicode=True, width=NEVER_FOLD
    )
    return str(text).removesuffix("\n")
