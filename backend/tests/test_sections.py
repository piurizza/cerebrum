"""Reading one section of a note over MCP, and the section a search names."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import upsert_note
from cerebrum.notes.sections import (
    LONG_SECTION_CHARS,
    NoSuchSectionError,
    best_section,
    read_section,
)
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")

_NOTE = """---
title: Shed
# Not a heading: a comment
---
Above all.

# Shed

Intro.

## Roof ##

Tar paper.

```sh
# Not a heading either
```

### Notes

Leaks in autumn.

## Walls

Oak.

### Notes

Paint in spring.
"""


def _sections(*names: str) -> list[str]:
    return [read_section(_NOTE, name)[0] for name in names]


def test_a_section_goes_on_to_the_next_heading_of_its_level() -> None:
    roof, walls = _sections("Roof", "walls")
    assert roof.startswith("## Roof ##\n\nTar paper.\n\n```sh\n# Not a heading")
    assert roof.endswith("### Notes\n\nLeaks in autumn.")
    assert walls == "## Walls\n\nOak.\n\n### Notes\n\nPaint in spring."


def test_a_name_can_say_what_the_section_is_under() -> None:
    for name in ("Walls > Notes", "shed > WALLS > notes", "## Walls >  Notes"):
        assert _sections(name) == ["### Notes\n\nPaint in spring."]


def test_a_refusal_has_the_names_that_work() -> None:
    with pytest.raises(NoSuchSectionError) as several:
        read_section(_NOTE, "Notes")
    assert several.value.matched
    assert several.value.names == ["Roof > Notes", "Walls > Notes"]
    with pytest.raises(NoSuchSectionError) as missing:
        read_section(_NOTE, "Not a heading either")
    assert not missing.value.matched
    assert missing.value.names == [
        "Shed",
        "Roof",
        "Roof > Notes",
        "Walls",
        "Walls > Notes",
    ]
    for name in missing.value.names:
        assert read_section(_NOTE, name)[0]


def test_a_heading_that_is_also_under_another_keeps_its_name() -> None:
    note = "# Log\n\none\n\n# Plan\n\n## Log\n\ntwo\n"
    assert read_section(note, "Log")[0] == "# Log\n\none"
    assert read_section(note, "Plan > Log")[0] == "## Log\n\ntwo"


def test_sections_that_nothing_tells_apart_come_together() -> None:
    note = "# Log\n\none\n\n# Log\n\ntwo\n"
    assert read_section(note, "log")[0] == "# Log\n\none\n\n# Log\n\ntwo"


def test_a_long_section_is_read_in_parts() -> None:
    long = "word " * (LONG_SECTION_CHARS // 5)
    note = f"# All\n\nShort.\n\n## One\n\n{long}\n\n### Deep\n\nx\n\n## Two\n\ny\n"
    assert read_section(note, "All") == ("# All\n\nShort.", ["One", "Two"])
    # Without sections of its own it comes whole.
    assert read_section(note.replace("### Deep", "Deep"), "One")[0].endswith(
        "Deep\n\nx"
    )


def test_headings_that_differ_in_capitals_come_together() -> None:
    note = "# Plan\n\n## TODO\n\none\n\n## Todo\n\ntwo\n"
    assert read_section(note, "todo")[0] == "## TODO\n\none\n\n## Todo\n\ntwo"


def test_a_heading_can_start_with_a_hash() -> None:
    note = "# #1 priority\n\none\n\n# 1 priority\n\ntwo\n"
    assert read_section(note, "#1 priority")[0] == "# #1 priority\n\none"
    assert read_section(note, "# 1 priority")[0] == "# 1 priority\n\ntwo"


def test_every_name_given_finds_its_section() -> None:
    rng = random.Random(7)
    texts = ["A", "a", "B", "A > B", "#1", "#", "", "x\x02y", "**A**", "[a](b.md)"]
    ends = ["", " ##", "\r"]
    for _ in range(3_000):
        note = "".join(
            f"{'#' * rng.randint(1, 4)} {rng.choice(texts)}{rng.choice(ends)}"
            f"\n\n\x02w{rng.randint(1, 4)}\x03\n\n"
            for _ in range(rng.randint(1, 7))
        )
        with pytest.raises(NoSuchSectionError) as refused:
            read_section(note, "none of them")
        best = best_section(note)
        for name in [*refused.value.names, *([best] if best else [])]:
            assert read_section(note, name)[0].startswith("#"), (note, name)


def test_thousands_of_headings_are_no_problem() -> None:
    note = "# All\n\n" + "".join(f"## Day {i}\n\n{'x' * 20}\n\n" for i in range(4_000))
    start = time.perf_counter()
    with pytest.raises(NoSuchSectionError):
        read_section(note, "Day")
    assert len(read_section(note, "All")[1]) == 4_000
    # It takes a small part of a second, and many when each name looks at every
    # section.
    assert time.perf_counter() - start < 3


@pytest.mark.parametrize(
    "note",
    [
        "",
        "---\ntitle: a\n---",
        "no heading",
        "```\n# code\n```",
        "#tag\n#",
        "# \r\n\r\ntext",
    ],
)
def test_odd_notes_are_no_error(note: str) -> None:
    with pytest.raises(NoSuchSectionError):
        read_section(note, "Any")


def _marked(*words: str) -> str:
    filler = "Other words here. " * 200
    text = f"# Shed\n\n{filler}\n\n## Roof\n\n{filler}\n\n### Tar\n\nleak tar\n\n"
    text += f"## Walls\n\n{filler} paint\n\n## Paint\n\nleak {filler}\n"
    for word in words:
        text = text.replace(word, f"\x02{word}\x03")
    return text


def test_the_best_section_has_the_rarest_words() -> None:
    assert best_section(_marked("leak", "tar")) == "Tar"
    assert best_section(_marked("paint")) == "Walls"
    # The mark can be in the heading, which is named without it.
    assert best_section(_marked("Paint", "leak")) == "Paint"
    assert best_section(_marked()) is None
    assert best_section("\x02word\x03 without a heading") is None
    assert best_section("# All\n\n\x02word\x03") is None
    # Read whole when the rarer word is above the first heading.
    assert best_section("\x02rare\x03\n\n# A\n\n\x02w\x03\n\n# B\n\n\x02w\x03") is None


@pytest.fixture
def served(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    yield vault
    get_settings.cache_clear()


def _call(db: IndexFile, tool: str, **arguments: object) -> list[str]:
    async def run() -> list[str]:
        async with Client(_mcp_server(db)) as client:
            answer = await client.call_tool(tool, arguments)
            return [block.text for block in answer.content]  # type: ignore[union-attr]

    return asyncio.run(run())


def test_search_names_the_section_that_get_note_reads(
    served: Path, db: IndexFile
) -> None:
    filler = "Nothing about it here. " * 200
    long = (
        f"---\ntitle: Garden\n---\n# Garden\n\n{filler}\n\n## Shed\n\nThe roof leaks.\n"
    )
    _write_note(served, "long.md", long)
    _write_note(served, "short.md", "# Short\n\n## Shed\n\nThe roof leaks.\n")
    for path in ("long.md", "short.md"):
        upsert_note(db, served, path)
    hits = {
        hit["path"]: hit
        for hit in json.loads(_call(db, "search-notes", query="roof")[0])
    }
    assert hits["long.md"]["section"] == "Shed"
    assert "section" not in hits["short.md"]

    text, about = _call(db, "get-note", path="long.md", section="Shed")
    assert text == "## Shed\n\nThe roof leaks."
    assert about == f"This section only, of a note of {len(long)} characters."
    # The version covers the whole note, so a part has none to replace it with.
    assert "version" not in about
    text, about = _call(db, "get-note", path="long.md", section="Shed", max_chars=7)
    assert text == "## Shed"
    assert about.startswith("Cut: the first 7 of 24 characters. ")


def test_a_wrong_section_is_answered_with_the_right_ones(
    served: Path, db: IndexFile
) -> None:
    _write_note(served, "a.md", "# A\n\n## Shed\n\nx\n")
    _write_note(served, "many.md", "".join(f"# Heading {i}\n\n" for i in range(900)))
    _write_note(served, "plain.md", "text\n")
    _write_note(served, "broken.md", "---\ntitle: a: b\n---\n# A\n\nx\n")
    assert "needs repair" in _call(db, "get-note", path="broken.md", section="A")[2]
    with pytest.raises(ToolError, match="No section of 'a.md' named 'Roof'. It has: "):
        _call(db, "get-note", path="a.md", section="Roof")
    with pytest.raises(ToolError, match="; and [0-9]+ more") as refused:
        _call(db, "get-note", path="many.md", section="Roof")
    assert len(str(refused.value)) < 3_500
    with pytest.raises(ToolError, match="It has no headings"):
        _call(db, "get-note", path="plain.md", section="Roof")
