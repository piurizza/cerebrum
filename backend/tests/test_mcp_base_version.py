"""`base_version` over MCP: a replace or delete of a note that changed since
the caller read it is refused, and nothing is written."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastmcp import FastMCP
from fastmcp.client.client import CallToolResult

from cerebrum.index.index_file import IndexFile
from cerebrum.notes.service import (
    NoteNotFoundError,
    NoteVersionConflictError,
    delete_note,
    read_note,
)
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _call as _call_tool
from tests.test_mcp_tools import _mcp_server, _write_note

pytestmark = pytest.mark.usefixtures("mcp_caller")

_NOTE = "---\ntitle: A\n---\nbody\n"


@pytest.fixture(name="mcp")
def _mcp(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FastMCP]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    yield _mcp_server(db)
    get_settings.cache_clear()


def _call(mcp: FastMCP, tool: str, **args: object) -> CallToolResult:
    return _call_tool(mcp, tool, args, raise_on_error=False)


def _text(result: CallToolResult) -> str:
    return str(result.content[0].text)


def _read(mcp: FastMCP, path: str) -> tuple[str, str]:
    """A note's text and version, as an agent gets them."""
    text, version = (block.text for block in _call(mcp, "get-note", path=path).content)
    return text, version.removeprefix("version: ")


def _saved_version(result: CallToolResult) -> str:
    assert not result.is_error, _text(result)
    return _text(result).split("(version ")[1].removesuffix(")")


def test_a_stale_replace_is_refused_and_a_retry_keeps_both_changes(
    vault: Path, mcp: FastMCP
) -> None:
    _write_note(vault, "a.md", _NOTE)
    text, version = _read(mcp, "a.md")
    _call(mcp, "append-to-note", path="a.md", content="from B")
    before = (vault / "a.md").read_bytes()

    refused = _call(
        mcp, "update-note", path="a.md", content=f"{text}\nfrom A", base_version=version
    )

    assert refused.is_error
    assert "get-note again" in _text(refused)
    # Neither the way around the check nor the version to pass it with.
    assert "*" not in _text(refused)
    assert _read(mcp, "a.md")[1] not in _text(refused)
    assert (vault / "a.md").read_bytes() == before

    text, version = _read(mcp, "a.md")
    retried = _call(
        mcp, "update-note", path="a.md", content=f"{text}\nfrom A", base_version=version
    )
    assert not retried.is_error
    saved = (vault / "a.md").read_text(encoding="utf-8")
    assert "from A" in saved and "from B" in saved


def test_a_change_made_on_disk_makes_the_version_stale(
    vault: Path, mcp: FastMCP
) -> None:
    _write_note(vault, "a.md", _NOTE)
    _, version = _read(mcp, "a.md")
    _write_note(vault, "a.md", f"{_NOTE}edited outside\n")

    result = _call(
        mcp, "update-note", path="a.md", content="mine", base_version=version
    )

    assert result.is_error
    assert "edited outside" in (vault / "a.md").read_text(encoding="utf-8")


def test_update_note_requires_base_version(vault: Path, mcp: FastMCP) -> None:
    _write_note(vault, "a.md", _NOTE)

    result = _call(mcp, "update-note", path="a.md", content="mine")

    assert result.is_error
    assert "base_version" in _text(result)
    assert (vault / "a.md").read_text(encoding="utf-8") == _NOTE


@pytest.mark.parametrize("base_version", ["", "mistyped"])
@pytest.mark.parametrize("tool", ["update-note", "delete-note"])
def test_an_unknown_version_is_refused(
    vault: Path, mcp: FastMCP, tool: str, base_version: str
) -> None:
    _write_note(vault, "a.md", _NOTE)
    args = {"content": "mine"} if tool == "update-note" else {}

    result = _call(mcp, tool, path="a.md", base_version=base_version, **args)

    assert result.is_error
    assert (vault / "a.md").read_text(encoding="utf-8") == _NOTE


def test_a_star_replaces_whatever_is_there_but_needs_a_note(
    vault: Path, mcp: FastMCP
) -> None:
    _write_note(vault, "a.md", _NOTE)

    replaced = _call(mcp, "update-note", path="a.md", content="mine", base_version="*")
    missing = _call(mcp, "update-note", path="b.md", content="mine", base_version="*")

    assert not replaced.is_error
    assert "mine" in (vault / "a.md").read_text(encoding="utf-8")
    assert missing.is_error
    assert "No note exists" in _text(missing)
    assert not (vault / "b.md").exists()


def test_each_whole_write_answers_with_the_next_base_version(
    vault: Path, mcp: FastMCP
) -> None:
    writes: list[tuple[str, dict[str, object]]] = [
        ("create-note", {"content": "one"}),
        ("update-note", {"content": "four", "base_version": "*"}),
    ]
    for tool, args in writes:
        version = _saved_version(_call(mcp, tool, path="a.md", **args))
        _saved_version(
            _call(
                mcp,
                "update-note",
                path="a.md",
                content=f"after {tool}",
                base_version=version,
            )
        )
        assert f"after {tool}" in (vault / "a.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("append-to-note", {"content": "mine"}),
        ("edit-note", {"old_text": "body", "new_text": "mine"}),
    ],
)
def test_a_partial_write_gives_no_version_that_hides_an_unseen_change(
    vault: Path, mcp: FastMCP, tool: str, args: dict[str, object]
) -> None:
    _write_note(vault, "a.md", _NOTE)
    text, version = _read(mcp, "a.md")
    _write_note(vault, "a.md", f"{_NOTE}edited outside\n")

    answer = _text(_call(mcp, tool, path="a.md", **args))
    replaced = _call(
        mcp, "update-note", path="a.md", content=text, base_version=version
    )

    # The caller never read the outside edit, so nothing it holds may pass.
    assert answer == "Saved 'a.md'"
    assert replaced.is_error
    saved = (vault / "a.md").read_text(encoding="utf-8")
    assert "edited outside" in saved and "mine" in saved


def test_delete_note_refuses_a_stale_version_and_keeps_the_note(
    vault: Path, mcp: FastMCP
) -> None:
    _write_note(vault, "a.md", _NOTE)
    _write_note(vault, "a.attachments/image.png", "png")
    _, stale = _read(mcp, "a.md")
    _call(mcp, "append-to-note", path="a.md", content="from B")

    refused = _call(mcp, "delete-note", path="a.md", base_version=stale)

    assert refused.is_error
    assert "get-note again" in _text(refused)
    assert "from B" in (vault / "a.md").read_text(encoding="utf-8")
    assert (vault / "a.attachments" / "image.png").exists()

    _, current = _read(mcp, "a.md")
    assert not _call(mcp, "delete-note", path="a.md", base_version=current).is_error
    assert not (vault / "a.md").exists()


def test_a_star_deletes_whatever_is_there(vault: Path, mcp: FastMCP) -> None:
    _write_note(vault, "a.md", _NOTE)

    assert not _call(mcp, "delete-note", path="a.md", base_version="*").is_error
    assert not (vault / "a.md").exists()


def test_the_delete_service_checks_the_version(vault: Path) -> None:
    _write_note(vault, "a.md", _NOTE)

    with pytest.raises(NoteVersionConflictError):
        delete_note(vault, "a.md", expected_version="stale")
    delete_note(vault, "a.md", expected_version=read_note(vault, "a.md").version)
    with pytest.raises(NoteNotFoundError):
        delete_note(vault, "a.md", expected_version="stale")
