"""Notes that another one replaced (`superseded_by`), and a new note that says
what another one says already."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum.index.indexer import upsert_note
from cerebrum.search import hybrid
from cerebrum.search.recall import recall
from cerebrum.search.similar import similar_note
from cerebrum.settings import get_settings
from tests.test_mcp_tools import _mcp_server

DEPLOY = (
    "Deploys go out from the staging branch every Tuesday morning after the "
    "integration checks pass and someone from operations has approved them."
)


def _add(db: sqlite3.Connection, vault: Path, path: str, text: str) -> None:
    (vault / path).write_text(text, encoding="utf-8")
    upsert_note(db, vault, path)


def test_a_replaced_note_comes_last_and_says_what_to_read(
    vault: Path, db: sqlite3.Connection
) -> None:
    # The better match by far, and still not the answer.
    old = "---\ntitle: Deploy\nsuperseded_by: Ops/New.md\n---\ndeploy deploy"
    _add(db, vault, "old.md", old)
    for number in range(3):
        filler = "filler " * 50
        _add(db, vault, f"new{number}.md", f"{filler} deploy")

    hits = hybrid.answer(db, "deploy").hits
    assert [hit.path for hit in hits][-1] == "old.md"
    assert hits[-1].superseded_by == "Ops/New.md"
    assert hits[0].superseded_by is None
    # Not pushed out of the answer by its own place in a short one.
    assert "old.md" not in [hit.path for hit in hybrid.answer(db, "deploy", 3).hits]
    # A prompt gets what holds now.
    assert "old.md" not in [hit.path for hit in recall(db, "how do we deploy", 5)]


def test_over_rest_also_in_a_list_by_filters(authenticated_client: TestClient) -> None:
    client = authenticated_client
    text = "---\nstatus: old\nsuperseded_by: '[[New]]'\n---\ndeploy"
    client.put("/api/notes/old.md", content=text)
    for query in ("deploy", "status:old"):
        [hit] = client.get("/api/search", params={"q": query}).json()
        assert hit["superseded_by"] == "[[New]]"


def test_a_note_nearly_like_another_is_named(
    vault: Path, db: sqlite3.Connection
) -> None:
    _add(db, vault, "deploys.md", DEPLOY)
    _add(db, vault, "copy.md", DEPLOY.replace("Tuesday", "Wednesday"))
    _add(db, vault, "other.md", "Deploys are approved by operations, see the list.")
    _add(db, vault, "short.md", "Deploys go out")

    assert similar_note(db, "copy.md") == "deploys.md"
    assert similar_note(db, "other.md") is None
    assert similar_note(db, "short.md") is None
    assert similar_note(db, "gone.md") is None
    # Days that repeat are meant to, and so are templates.
    _add(db, vault, "2026-12-25.md", f"Weekly retro with the whole team {DEPLOY[:60]}")
    (vault / "templates").mkdir()
    _add(db, vault, "templates/retro.md", "Weekly retro with the whole team, who came")
    _add(db, vault, "retro.md", "Weekly retro with the whole team, who came")
    assert similar_note(db, "2026-12-25.md") is None
    assert similar_note(db, "retro.md") == "templates/retro.md"
    assert similar_note(db, "retro.md", "/templates/") is None
    assert similar_note(db, "templates/retro.md", "templates") is None
    _add(
        db, vault, "2026-12-26.md", "Lunch menu of the canteen: soup, bread, fish, rice"
    )
    _add(db, vault, "menu.md", "Lunch menu of the canteen: soup, bread, fish, rice")
    assert similar_note(db, "menu.md") is None


def test_every_shape_of_superseded_by_is_shown(
    vault: Path, db: sqlite3.Connection
) -> None:
    long = "see " * 100
    for path, value in {"a.md": "[x.md, y.md]", "b.md": long, "c.md": '""'}.items():
        _add(db, vault, path, f"---\nsuperseded_by: {value}\n---\ndeploy")
    shown = {hit.path: hit.superseded_by for hit in hybrid.answer(db, "deploy").hits}
    assert shown["a.md"] == "x.md, y.md"
    assert (shown["b.md"] or "").startswith("see see") and len(
        shown["b.md"] or ""
    ) == 201
    assert shown["c.md"] is None


@pytest.mark.usefixtures("mcp_caller")
def test_create_note_warns_and_saves_all_the_same(
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()

    async def create(path: str, content: str) -> Any:
        async with Client(_mcp_server(db)) as client:
            answer = await client.call_tool(
                "create-note", {"path": path, "content": content}
            )
            return answer.content[0].text  # type: ignore[union-attr]

    assert "\n" not in asyncio.run(create("a.md", DEPLOY))
    answer = asyncio.run(create("b.md", DEPLOY))
    assert answer.startswith("Saved 'b.md' (version ")
    assert "'a.md' says nearly the same" in answer
    assert "superseded_by: b.md" in answer
    assert (vault / "b.md").is_file()
