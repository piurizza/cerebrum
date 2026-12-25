"""`POST /api/tags/rename`."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.notes.parser import parse_note
from cerebrum.notes.tag_rename import clean_tag, rename_tag


def _renamed(tmp_path: Path, text: str, old: str = "work", new: str = "job") -> str:
    file = tmp_path / "a.md"
    file.write_bytes(text.encode())
    list(rename_tag(tmp_path, ["a.md"], old, new))
    return file.read_bytes().decode()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("tags: [home, work] # mine", "tags: [home, job] # mine"),
        ("tags: [Work/Acme, '#work', workshop]", "tags: [job/Acme, job, workshop]"),
        (
            "tags:\n  - work # first\n  - 2026\nx: 1",
            "tags:\n  - job # first\n  - 2026\nx: 1",
        ),
        ("tags:\n- \"work\"\n- 'work/b'", "tags:\n- job\n- job/b"),
        # One that is there already goes.
        ("tags: [work, Job, a] # c", "tags: [Job, a] # c"),
        ("tags:\n- work\n- Work\n- a\n# end\nx: 1", "tags: [job, a]\n# end\nx: 1"),
        # Not a list, so not a tag, and not in the text.
        ("tags: work", "tags: work"),
        ("a: [work]", "a: [work]"),
    ],
)
def test_only_the_tag_changes(tmp_path: Path, before: str, after: str) -> None:
    text = "---\ntitle: 'A'\n{}\n---\n\n#work [x](y.md)  \n"
    assert _renamed(tmp_path, text.format(before)) == text.format(after)


def test_line_endings_and_the_mark_stay(tmp_path: Path) -> None:
    text = "\ufeff---\r\ntags: [work]\r\n---\r\nText\r\n"
    assert _renamed(tmp_path, text) == text.replace("work", "job")


@pytest.mark.parametrize("new", ["a, b", "yes", "a: b", "[x]", "42", "été/x y", "-"])
def test_a_tag_yaml_could_read_otherwise(tmp_path: Path, new: str) -> None:
    text = _renamed(tmp_path, "---\ntags: [z, work, work/c]\n---\n", new=new)
    assert parse_note("a.md", text).tags == ["z", new, f"{new}/c"]


def test_a_tag_goes_under_itself_once(tmp_path: Path) -> None:
    before = "---\ntags: [work, work/c, work/old, work/old/d]\n---\n"
    assert parse_note("a.md", _renamed(tmp_path, before, new="work/old")).tags == [
        "work/old/c",
        "work/old",
        "work/old/d",
    ]


def test_a_note_that_has_the_new_spelling_stays(tmp_path: Path) -> None:
    before = "---\ntags: [Work, a]\nupdated: 2026-01-01T00:00:00Z\n---\n"
    assert _renamed(tmp_path, before, new="Work") == before


def test_shared_values_are_written_out(tmp_path: Path) -> None:
    text = _renamed(tmp_path, "---\na: &t work\ntags: [*t, b]\n---\nText\n")
    assert text == "---\na: work\ntags:\n- job\n- b\n---\nText\n"


@pytest.mark.parametrize("tag", ["", " # ", "/", "a//b", 'a"b', "a\nb", "x" * 201])
def test_what_is_no_tag(tag: str) -> None:
    with pytest.raises(ValueError, match="tag"):
        clean_tag(tag)


def test_over_the_api(authenticated_client: TestClient, vault: Path) -> None:
    client = authenticated_client
    for path, tags in {"a": "work", "b": "Work/x, job", "c": "workshop"}.items():
        client.put(f"/api/notes/{path}.md", content=f"---\ntags: [{tags}]\n---\n")
    (vault / "bad.md").write_text("---\ntags: [work\n---\n")
    before = (vault / "c.md").read_bytes()

    answer = client.post(
        "/api/tags/rename", json={"tag": "#WORK", "new_tag": " #job/ "}
    )

    assert answer.json() == {"tag": "job", "changed": 2, "failed": []}
    tags = {note["path"]: note["tags"] for note in client.get("/api/notes").json()}
    assert tags["a.md"] == ["job"]
    assert tags["b.md"] == ["job/x", "job"]
    assert (vault / "c.md").read_bytes() == before
    again = client.post("/api/tags/rename", json={"tag": "work", "new_tag": "job"})
    assert again.status_code == 404
    refused = client.post("/api/tags/rename", json={"tag": "job", "new_tag": "/"})
    assert refused.status_code == 422


def test_a_note_that_cant_be_changed_is_named(
    authenticated_client: TestClient, vault: Path
) -> None:
    for name in ("a", "b"):
        authenticated_client.put(
            f"/api/notes/{name}.md", content="---\ntags: [work]\n---\n"
        )
    (vault / "a.md").write_bytes(b"---\ntags: [work]\n---\n\xff")
    answer = authenticated_client.post(
        "/api/tags/rename", json={"tag": "work", "new_tag": "job"}
    )
    assert answer.json() == {"tag": "job", "changed": 1, "failed": ["a.md"]}
