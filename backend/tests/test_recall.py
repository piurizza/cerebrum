"""`search/recall.py` and `POST /api/recall`: the notes that answer a prompt."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.index.db import connect_in_memory
from cerebrum.index.indexer import rebuild_index
from cerebrum.search.recall import MOST_WORDS, recall
from tests.mcp_test_support import issue_test_access_token
from tests.test_vault_routes import sign_up_member

_REPLAY = Path(__file__).parent / "fixtures" / "search_replay"


@pytest.fixture(scope="module", name="conn")
def _conn() -> sqlite3.Connection:
    conn = connect_in_memory()
    rebuild_index(conn, _REPLAY / "vault")
    return conn


def _paths(conn: sqlite3.Connection, prompt: str, k: int = 5) -> list[str]:
    return [hit.path for hit in recall(conn, prompt, k)]


def _indexed(folder: Path, notes: dict[str, str]) -> sqlite3.Connection:
    for name, text in notes.items():
        (folder / name).write_text(text, encoding="utf-8")
    conn = connect_in_memory()
    rebuild_index(conn, folder)
    return conn


def test_whole_prompts_find_their_note_and_others_little(
    conn: sqlite3.Connection,
) -> None:
    lines = (_REPLAY / "prompts.jsonl").read_text(encoding="utf-8").splitlines()
    prompts = [json.loads(line) for line in lines]
    answered = [p for p in prompts if p["expected"]]
    others = [p for p in prompts if not p["expected"]]

    found = [p["expected"] in _paths(conn, p["query"]) for p in answered]
    little = [len(_paths(conn, p["query"])) <= 1 for p in others]

    # Search gives five notes for each of these, whether one answers or not.
    assert (len(found), len(little)) == (24, 8)
    assert sum(found) == 24
    assert sum(little) >= 7


def test_a_prompt_of_common_words_only_gets_nothing(tmp_path: Path) -> None:
    conn = _indexed(tmp_path, {f"{n}.md": f"the thing and topic{n}" for n in range(12)})

    assert not _paths(conn, "and the thing?")
    assert _paths(conn, "and the thing with topic7?") == ["7.md"]


@pytest.mark.parametrize("prompt", ["", "  ?! ", "\0", "\ud800", '"', "zebra AND ("])
def test_a_prompt_without_a_known_word_gets_nothing(
    conn: sqlite3.Connection, prompt: str
) -> None:
    assert not _paths(conn, prompt)


def test_an_id_finds_its_note_whatever_else_is_said(tmp_path: Path) -> None:
    notes = {
        f"{n}.md": f"Ticket ABC-{n}, about water and fire" for n in range(120, 140)
    }
    conn = _indexed(tmp_path, {**notes, "mr.md": "merged as !245", "x.md": "245 eggs"})
    chat = "please look again at what we said yesterday evening about "

    assert _paths(conn, chat + "ABC-123 and its deadline") == ["123.md"]
    assert _paths(conn, chat + "#ABC-123")[0] == "123.md"
    assert set(_paths(conn, chat + "#245")) == {"mr.md", "x.md"}


def test_an_id_that_no_note_has_leaves_its_words(conn: sqlite3.Connection) -> None:
    for prompt in ("my ficus is sick, see ficus-2.jpg", "run ops/phishing-v2.sh"):
        assert _paths(conn, prompt)

    found = _paths(conn, "why is my ficus-2.jpg so yellow?")
    assert found[0] == "personal/houseplants.md"


def test_a_number_in_a_prompt_names_no_note(tmp_path: Path) -> None:
    notes = {f"{n}.md": f"Take 1.5 cups of water{n}" for n in range(5)}
    others = {f"o{n}.md": f"other{n}" for n in range(30)}
    conn = _indexed(tmp_path, {**notes, **others})

    assert not _paths(conn, "make the line height 1.5 in the css of the sidebar")


def test_a_rare_word_that_starts_many_others_counts(tmp_path: Path) -> None:
    words = ("card", "care", "career", "carry")
    notes = {f"{n}.md": f"{words[n % 4]} number{n}" for n in range(40)}
    conn = _indexed(tmp_path, {**notes, "car.md": "Our car goes to the garage"})

    assert _paths(conn, "when does my car need service?") == ["car.md"]


def test_a_long_note_with_every_word_counts_beside_a_short_one(
    tmp_path: Path,
) -> None:
    guide = "move the printer to another floor, connect cables, restart driver"
    notes = {
        "guide.md": f"{guide} " + " ".join(f"filler{n}" for n in range(1500)),
        "printer.md": "---\ntitle: Printer\n---\nprinter",
        **{f"{n}.md": f"other{n} things" for n in range(30)},
    }
    conn = _indexed(tmp_path, notes)

    prompt = "how to move printer: connect cables, restart driver, which floor?"
    assert "guide.md" in _paths(conn, prompt)


def test_a_crafted_prompt_does_not_hold_the_index(tmp_path: Path) -> None:
    text = "t 1 " * 300
    conn = _indexed(tmp_path, {f"{n}.md": text for n in range(300)})
    begin = time.perf_counter()

    for prompt in ("T-1-" * 200_000, " ".join(f"T-1-T-{n}" for n in range(9_000))):
        recall(conn, prompt, 5)

    # Whole seconds for each before ids had a longest length.
    assert time.perf_counter() - begin < 5


def test_what_looks_like_a_tag_or_a_quote_is_plain_text(
    conn: sqlite3.Connection,
) -> None:
    prompt = '#cooking "sourdough starter overnight" -#home how long for the bread?'

    assert _paths(conn, prompt)[0] == "personal/sourdough.md"


def test_one_rare_word_in_a_long_prompt_gives_one_note(
    conn: sqlite3.Connection,
) -> None:
    chat = "which neighbourhood suits grandparents walking slowly beside toddlers in "

    assert _paths(conn, chat + "Kyoto") == ["personal/japan-trip.md"]


def test_the_question_counts_before_and_after_a_long_paste(
    conn: sqlite3.Connection,
) -> None:
    paste = " ".join(f"0x{n:06x}" for n in range(MOST_WORDS * 5))
    question = "my ficus has yellow leaves, too much water?"

    for prompt in (f"{question} {paste}", f"{paste} {question}"):
        assert _paths(conn, prompt)[0] == "personal/houseplants.md"


def test_a_note_says_how_it_matched(conn: sqlite3.Connection) -> None:
    whole = recall(conn, "ficus monstera", 5)[0]
    part = recall(conn, "ficus monstera zebra", 5)[0]

    assert (whole.match, part.match) == ("all", "some")
    assert whole.score and whole.score > 0
    assert whole.snippet and "ficus" in whole.snippet


def test_a_vault_of_one_note_or_none_works(tmp_path: Path) -> None:
    assert not _paths(connect_in_memory(), "ficus")
    conn = _indexed(tmp_path, {"a.md": "ficus and water"})
    assert _paths(conn, "ficus") == ["a.md"]


# The route.


@pytest.fixture
def admin(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> TestClient:
    work = tmp_path / "work"
    work.mkdir()
    for number in range(3):
        # The fewer other words, the better the note.
        text = "apple" + " filler" * 3 * number
        (vault / f"m{number}.md").write_text(text, encoding="utf-8")
        (work / f"w{number}.md").write_text(text, encoding="utf-8")
    for number in range(9):
        (vault / f"other{number}.md").write_text("pear", encoding="utf-8")
        (work / f"other{number}.md").write_text("pear", encoding="utf-8")
    monkeypatch.setenv(
        "CEREBRUM_VAULTS", json.dumps([{"name": "work", "path": str(work)}])
    )
    client: TestClient = request.getfixturevalue("client")
    client.headers["Authorization"] = f"Bearer {issue_test_access_token(client)}"
    return client


def _recalled(client: TestClient, **body: Any) -> list[str]:
    response = client.post("/api/recall", json={"prompt": "an apple?", **body})
    assert response.status_code == 200, response.text
    return [f"{note['vault']}:{note['path']}" for note in response.json()["notes"]]


def test_the_route_looks_in_the_main_vault_or_in_those_named(admin: TestClient) -> None:
    assert _recalled(admin) == ["default:m0.md", "default:m1.md", "default:m2.md"]
    assert _recalled(admin, vaults=["work", "default"], k=3) == [
        "work:w0.md",
        "default:m0.md",
        "work:w1.md",
    ]
    assert not _recalled(admin, prompt="nothing like it")


def test_a_read_only_token_may_recall(admin: TestClient) -> None:
    token = admin.post("/api/tokens", json={"name": "hook", "read_only": True}).json()
    admin.headers["Authorization"] = f"Bearer {token['token']}"

    assert len(_recalled(admin)) == 3


def test_a_vault_out_of_reach_fails_the_whole_call(admin: TestClient) -> None:
    response = admin.post(
        "/api/recall",
        json={"prompt": "apple", "vaults": ["default", "work"]},
        headers=sign_up_member(admin),
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Vault not found: work"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"prompt": "a", "k": 0},
        {"prompt": "a", "k": 21},
        {"prompt": "a", "vaults": []},
        {"prompt": "a", "vaults": [""]},
        {"prompt": "a", "vault": "work"},
    ],
)
def test_what_it_does_not_take_is_refused(
    admin: TestClient, body: dict[str, Any]
) -> None:
    assert admin.post("/api/recall", json=body).status_code == 422


def test_the_main_vaults_name_is_not_told_to_an_outsider(admin: TestClient) -> None:
    outsider = sign_up_member(admin)
    default = {"access_without_rule": "none"}
    set_to = admin.put("/api/vaults/default/access-default", json=default)
    assert set_to.status_code == 200, set_to.text

    response = admin.post("/api/recall", json={"prompt": "apple"}, headers=outsider)

    assert response.status_code == 404
    assert response.json()["detail"] == "Vault not found"
