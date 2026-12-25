"""A save changes the lines Cerebrum owns and nothing else in the file."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.notes import frontmatter_edit
from cerebrum.notes.frontmatter_block import first_body_line
from cerebrum.notes.parser import InvalidNoteContentError, parse_note, render_note
from cerebrum.notes.service import (
    modify_note,
    move_note,
    retarget_note_links,
    write_note,
)

_NOW = datetime(2026, 12, 24, 10, 30, tzinfo=UTC)
_STAMP = "'2026-12-24T10:30:00+00:00'"
_BOTH = f"created: {_STAMP}\nupdated: {_STAMP}\n"

_LONG = "a description that is a good deal longer than the eighty columns YAML folds at"
_NOTE = f"""---
# Kept by hand
title: "Quoted: title"
tags: [a, 'b']   # flow
description: {_LONG}, and then some more
created: 2026-01-02T03:04:05Z
updated: 2026-01-02T03:04:05Z  # last saved
zeta: 'single'
alpha: {{x: 1}}
---

# Heading

Text with [a link](old.md).


"""


def _render(raw: str) -> str:
    parsed = parse_note("note.md", raw)
    parsed.updated = _NOW
    if parsed.created is None:
        parsed.created = _NOW
    return render_note(parsed)


def _changed_lines(before: bytes, after: bytes) -> list[bytes]:
    old, new = before.split(b"\n"), after.split(b"\n")
    assert len(old) == len(new)
    return [line for line, was in zip(new, old, strict=True) if line != was]


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("mark", ["", "\ufeff"])
@pytest.mark.parametrize(
    "save",
    [
        lambda vault, text: write_note(vault, "n.md", text),
        lambda vault, _: modify_note(vault, "n.md", lambda text: text),
    ],
    ids=["write", "modify"],
)
def test_a_save_changes_only_the_updated_line(
    vault: Path, save: Callable[[Path, str], object], newline: str, mark: str
) -> None:
    before = f"{mark}{_NOTE.replace('\n', newline)}".encode()
    (vault / "n.md").write_bytes(before)

    save(vault, _NOTE)

    changed = _changed_lines(before, (vault / "n.md").read_bytes())
    assert len(changed) == 1
    assert changed[0].startswith(b"updated: '20")
    assert changed[0].rstrip().endswith(b"# last saved")


def test_a_put_changes_only_the_updated_line(
    authenticated_client: TestClient, vault: Path
) -> None:
    (vault / "n.md").write_text(_NOTE, encoding="utf-8")

    response = authenticated_client.put("/api/notes/n.md", content=_NOTE)

    assert response.status_code == 200
    changed = _changed_lines(_NOTE.encode(), (vault / "n.md").read_bytes())
    assert [line[:8] for line in changed] == [b"updated:"]


def test_a_rename_changes_only_links_and_updated_in_linking_notes(vault: Path) -> None:
    before = _NOTE.replace("\n", "\r\n").encode()
    (vault / "n.md").write_bytes(before)
    (vault / "old.md").write_text("# Old\n", encoding="utf-8")

    move_note(vault, "old.md", "new.md")

    changed = _changed_lines(before, (vault / "n.md").read_bytes())
    assert [line[:8] for line in changed] == [b"updated:", b"Text wit"]
    assert changed[1] == b"Text with [a link](new.md).\r"


def test_a_rename_with_a_title_changes_the_title_in_place(vault: Path) -> None:
    (vault / "n.md").write_text(_NOTE, encoding="utf-8")

    move_note(vault, "n.md", "n.md", title="New: title # 2")

    changed = _changed_lines(_NOTE.encode(), (vault / "n.md").read_bytes())
    assert changed[0] == b"title: 'New: title # 2'"
    assert [line[:8] for line in changed[1:]] == [b"updated:"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Text", f"---\n{_BOTH}---\n\nText\n"),
        ("", f"---\n{_BOTH}---\n"),
        (
            "\n\nText  \n\n",
            f"---\n{_BOTH}---\n\n\nText  \n\n",
        ),
        (
            "---\nlone rule, no block\n",
            f"---\n{_BOTH}---\n\n---\nlone rule, no block\n",
        ),
        ("---\n---\nText\n", f"---\n{_BOTH}---\nText\n"),
        (
            "---\n# only a comment\n---\n",
            f"---\n# only a comment\n{_BOTH}---\n",
        ),
        (
            "---\ncreated: 2020-01-01\n---",
            f"---\ncreated: 2020-01-01\nupdated: {_STAMP}\n---\n",
        ),
        (
            "---\ncreated:  # unset\nupdated:\n---\nText\n",
            f"---\ncreated: {_STAMP}  # unset\nupdated: {_STAMP}\n---\nText\n",
        ),
        (
            "---\n  a: 1\n  created: 2020-01-01\n---\nText\n",
            f"---\n  a: 1\n  created: 2020-01-01\n  updated: {_STAMP}\n---\nText\n",
        ),
        (
            "\n---\n'updated': \"2020-01-01\"\ncreated: 2020-01-01\n---\nText\n",
            f"\n---\n'updated': {_STAMP}\ncreated: 2020-01-01\n---\nText\n",
        ),
    ],
)
def test_where_the_managed_keys_go(raw: str, expected: str) -> None:
    assert _render(raw) == expected


# Shapes of frontmatter people and other tools write, `created` included so
# that `updated` is all a save has to set.
_SHAPES = [
    "a: 1",
    "a: [1, two, 'three']",
    "a:\n  - 1\n  - b: 2\n    c: 3",
    "a: {b: {c: 1}}",
    "a: |\n  two\n\n  lines\n",
    "a: |+\n  kept\n\n",
    "a: >-\n  folded\n  text",
    "a: one\n  plain value\n  over lines",
    'a: "with \\u00e9 and \\n"',
    "a: è un'idea",
    "a: ~\nb:\nc: ''",
    "a: 2026-01-01\nb: 2026-01-01 10:00:00",
    "a: &x [1]\nb: *x",
    "base: &b {k: 1}\nother:\n  <<: *b\n  j: 2",
    "2024: a number\ntrue: a boolean",
    "a: !!str 5",
    "a: 'has --- in it'",
    "a: 0x1F\nb: 1_000\nc: 1e3",
    "nested:\n  updated: not this one\n  created: nor this",
    "# comment\n\na: 1\n\n# last comment",
    "? a\n: 1",
]


@pytest.mark.parametrize("updated", ["", "updated: 2020-01-01T00:00:00Z\n"])
@pytest.mark.parametrize("shape", _SHAPES)
def test_every_other_key_and_line_survives(shape: str, updated: str) -> None:
    raw = f"---\n{shape.rstrip(' ')}\ncreated: 2020-01-01\n{updated}---\nText\n"
    if shape.startswith("2024"):
        # python-frontmatter can't read such keys: the save is refused.
        with pytest.raises(InvalidNoteContentError):
            parse_note("note.md", raw)
        return
    before = parse_note("note.md", raw)

    saved = _render(raw)

    after = parse_note("note.md", saved)
    assert {**after.metadata, "updated": None} == {**before.metadata, "updated": None}
    assert after.updated == _NOW
    assert after.body == before.body
    kept = [line for line in saved.split("\n") if not line.startswith("updated:")]
    assert kept == [ln for ln in raw.split("\n") if not ln.startswith("updated:")]
    assert _render(saved) == saved


@pytest.mark.parametrize(
    "block",
    [
        "{a: 1, updated: 2020-01-01}",
        "a: 1\nupdated: 2020-01-01\nupdated: 2021-01-01",
        "x: &m {updated: 2020-01-01}\na: 1\n<<: *m",
    ],
    ids=["flow mapping", "key twice", "merged key"],
)
def test_a_block_that_cant_be_edited_in_place_is_written_anew(
    block: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        saved = _render(
            f"---\n{block}\ncreated: 2020-01-01\n---\nText\n".replace(
                "}\ncreated: 2020-01-01", "}", 1 if block.startswith("{") else 0
            )
        )

    after = parse_note("note.md", saved)
    assert after.updated == _NOW
    assert after.metadata["a"] == 1
    assert after.body == "Text"
    assert "note.md can't be edited in place" in caplog.text


def test_a_date_written_over_lines_is_replaced_in_place() -> None:
    raw = "---\nupdated: >-\n  2020-01-01\n# kept\ncreated: 2020-01-01\n---\nText\n"
    assert _render(raw) == raw.replace(">-\n  2020-01-01", f"'{_NOW.isoformat()}'")


@pytest.mark.parametrize(
    "text",
    [
        "---\nA quote between rules\n---\n# Heading\n",
        "---\n- one\n- two\n---\nText\n",
        "---\n2026\n---\nText\n",
        "---\n**bold** and `code`\n---\nText\n",
        "---\n> a quote: really\n---\nText\n",
        "---\n- [ ] a task\n- [x] done: yes\n---\nText\n",
        '{\n"title": "J"\n}\n\nText\n',
        "{\nnot JSON\n}\n",
        '+++\ntitle = "T"\n+++\nText\n',
    ],
    ids=["text", "list", "number", "bold", "quote", "tasks", "json", "brace", "toml"],
)
def test_a_leading_block_without_yaml_keys_is_text_and_survives_saves(
    vault: Path, text: str
) -> None:
    parsed = parse_note("n.md", text)
    assert (parsed.title, parsed.metadata, parsed.body) == ("n", {}, text.strip())

    write_note(vault, "n.md", text)
    first = (vault / "n.md").read_text(encoding="utf-8")
    assert first.endswith(f"---\n\n{text}")

    write_note(vault, "n.md", first)
    again = (vault / "n.md").read_text(encoding="utf-8")
    assert again.endswith(f"---\n\n{text}")
    assert again.count("created:") == 1


# The web app's preview runs the same cases (`noteContent.test.ts`).
_BLOCKS = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "frontmatter-blocks.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("case", _BLOCKS, ids=lambda case: case["name"])
def test_what_counts_as_frontmatter(vault: Path, case: dict[str, Any]) -> None:
    note, lines = case["note"], case["frontmatterLines"]

    assert first_body_line(note) == lines + 1
    if case["name"].startswith("broken"):
        return
    body = "".join(note.splitlines(keepends=True)[lines:])
    assert parse_note("n.md", note).body == body.strip()
    write_note(vault, "n.md", note)
    assert (vault / "n.md").read_text(encoding="utf-8").endswith(body)


def test_task_lines_count_from_the_top_when_a_note_opens_with_rules() -> None:
    parsed = parse_note("n.md", "---\n- [ ] in it\n---\n- [ ] after it\n")

    assert [(task.line, task.text) for task in parsed.tasks] == [
        (2, "in it"),
        (4, "after it"),
    ]


@pytest.mark.parametrize(
    "note",
    [
        "[x](old.md)\n",
        "---\nfoo: 1  # mine\n---\n[x](old.md)\n",
        "---\n{status: 'draft'}  # mine\n---\n[x](old.md)\n",
        "---\nstatus:\tdraft  # mine\n---\n[x](old.md)\n",
        "---\n{}\n---\n[x](old.md)\n",
        "  [x](old.md)\n\n",
    ],
)
@pytest.mark.parametrize("on_disk", [False, True], ids=["move", "watcher"])
def test_a_rename_adds_no_lines_to_a_linking_note(
    vault: Path, note: str, on_disk: bool
) -> None:
    (vault / "n.md").write_text(note, encoding="utf-8")
    (vault / "old.md").write_text("Old\n", encoding="utf-8")

    if on_disk:
        (vault / "old.md").rename(vault / "new.md")
        retarget_note_links(vault, "old.md", "new.md")
    else:
        move_note(vault, "old.md", "new.md")

    after = (vault / "n.md").read_text(encoding="utf-8")
    assert after == note.replace("old.md", "new.md")


def test_a_moved_note_keeps_having_no_frontmatter(vault: Path) -> None:
    (vault / "n.md").write_text("[x](b.md)\n", encoding="utf-8")

    move_note(vault, "n.md", "sub/n.md")

    after = (vault / "sub" / "n.md").read_text(encoding="utf-8")
    assert after == "[x](../b.md)\n"


def test_an_empty_created_is_filled_in_its_place(vault: Path) -> None:
    text = "---\ntitle: T\ncreated:\nfoo: 1\n---\nText\n"

    write_note(vault, "n.md", text)

    lines = (vault / "n.md").read_text(encoding="utf-8").splitlines()
    assert [line.split(":")[0] for line in lines[1:5]] == [
        "title",
        "created",
        "foo",
        "updated",
    ]
    assert lines[2].startswith("created: '20")


def test_mixed_line_endings_become_the_more_common_kind(vault: Path) -> None:
    (vault / "n.md").write_bytes(b"one\r\ntwo\r\nthree\n")

    modify_note(vault, "n.md", lambda text: text)

    saved = (vault / "n.md").read_bytes()
    assert saved.count(b"\n") == saved.count(b"\r\n")


@pytest.mark.parametrize(
    ("step", "wrong"),
    [("_edit_block", "a: 2\n"), ("_replace_body", "other text\n")],
)
def test_a_wrong_edit_is_never_written(
    monkeypatch: pytest.MonkeyPatch, step: str, wrong: str
) -> None:
    """The parse of the result is the safety net: whatever an edit gets wrong,
    the note is written from what was parsed instead."""
    monkeypatch.setattr(frontmatter_edit, step, lambda *_: wrong)

    after = parse_note("note.md", _render("---\na: 1\n---\nText\n"))

    assert (after.metadata["a"], after.body, after.updated) == (1, "Text", _NOW)


def test_a_title_over_several_lines_is_saved(vault: Path) -> None:
    (vault / "n.md").write_text(_NOTE, encoding="utf-8")

    note, _ = move_note(vault, "n.md", "n.md", title="One\nTwo")

    assert parse_note("n.md", note.content).title == "One\nTwo"
