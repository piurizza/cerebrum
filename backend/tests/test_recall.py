"""`search/recall.py` and `POST /api/recall`: the notes that answer a prompt."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.index.db import connect_in_memory
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import rebuild_index
from cerebrum.search.recall import MOST_WORDS, recall
from tests.mcp_test_support import issue_test_access_token
from tests.test_vault_routes import sign_up_member

_REPLAY = Path(__file__).parent / "fixtures" / "search_replay"


@pytest.fixture(scope="module", name="conn")
def _conn() -> IndexFile:
    conn = connect_in_memory()
    rebuild_index(conn, _REPLAY / "vault")
    return conn


def _paths(conn: IndexFile, prompt: str, k: int = 5) -> list[str]:
    return [hit.path for hit in recall(conn, prompt, k)]


def _indexed(folder: Path, notes: dict[str, str]) -> IndexFile:
    for name, text in notes.items():
        (folder / name).write_text(text, encoding="utf-8")
    conn = connect_in_memory()
    rebuild_index(conn, folder)
    return conn


def test_whole_prompts_find_their_note_and_others_nothing(
    conn: IndexFile,
) -> None:
    lines = (_REPLAY / "prompts.jsonl").read_text(encoding="utf-8").splitlines()
    prompts = [json.loads(line) for line in lines]
    answered = [p for p in prompts if p["expected"]]
    others = [p for p in prompts if not p["expected"]]

    found = [p["expected"] in _paths(conn, p["query"]) for p in answered]
    quiet = [not _paths(conn, p["query"]) for p in others]

    # Search gives five notes for each of these, whether one answers or not.
    assert (len(found), len(quiet)) == (24, 20)
    assert sum(found) >= 23
    assert sum(quiet) >= 18


def test_a_prompt_of_common_words_only_gets_nothing(tmp_path: Path) -> None:
    conn = _indexed(tmp_path, {f"{n}.md": f"the thing and topic{n}" for n in range(12)})

    assert not _paths(conn, "and the thing?")
    assert _paths(conn, "and the thing with topic7?") == ["7.md"]


def test_words_of_any_talk_are_no_sign_of_a_note(tmp_path: Path) -> None:
    notes = {f"{n}.md": f"other{n} things" for n in range(30)}
    conn = _indexed(
        tmp_path,
        {
            **notes,
            "party.md": "Thanks to everyone, the morning sounds perfect",
            "tests.md": "---\ntitle: How we run the test\n---\nWith pytest",
        },
    )

    assert not _paths(conn, "thanks, sounds perfect. go on tomorrow morning")
    # Enough of them in a title are.
    assert _paths(conn, "how do we run a single test in this project?") == ["tests.md"]


@pytest.mark.parametrize(
    "prompt", ["code review", "Where is our code review?", "next steps", "moving"]
)
def test_a_title_of_plain_words_is_found_by_its_name(
    tmp_path: Path, prompt: str
) -> None:
    titles = ("Code review", "Next steps", "Moving")
    notes = {f"{n}.md": f"other{n} things" for n in range(30)}
    named = {f"{t}.md": f"---\ntitle: {t}\n---\nText" for t in titles}
    conn = _indexed(tmp_path, {**notes, **named})

    [found] = recall(conn, prompt, 5)
    assert found.title.lower() in prompt.lower()


def test_a_long_prompt_has_a_title_of_plain_words_only_in_a_row(
    tmp_path: Path,
) -> None:
    notes = {f"{n}.md": f"other{n} things" for n in range(30)}
    named = {"a.md": "---\ntitle: What we do\n---\nText"}
    conn = _indexed(tmp_path, {**notes, **named})
    talk = "please look at it again and tell me how it was before the last change "

    assert not _paths(conn, talk * 2 + "what if we wait, or do it now?")
    assert _paths(conn, talk * 2 + "where is what we do?") == ["a.md"]


def test_a_few_plain_words_of_a_description_are_no_sign(tmp_path: Path) -> None:
    notes = {f"{n}.md": f"other{n} things" for n in range(30)}
    about = "---\ntitle: Pears\ndescription: Go on and keep it short\n---\nText"
    conn = _indexed(tmp_path, {**notes, "a.md": about})

    assert not _paths(conn, "keep it short please and go on")


def test_a_note_is_found_behind_many_with_the_talk_of_a_prompt(
    tmp_path: Path,
) -> None:
    talk = {f"{n}.md": "please help me again tomorrow, thanks" for n in range(8)}
    notes = {f"o{n}.md": f"other{n} things" for n in range(60)}
    long = "gasket " + " ".join(f"filler{n}" for n in range(900))
    conn = _indexed(tmp_path, {**talk, **notes, "a.md": long})

    prompt = "please help me again tomorrow with the gasket, thanks"
    assert _paths(conn, prompt, 1) == ["a.md"]


def test_a_chance_word_of_a_prompt_gives_nothing_unless_a_title_has_it(
    tmp_path: Path,
) -> None:
    notes = {f"{n}.md": f"other{n} things" for n in range(50)}
    conn = _indexed(tmp_path, {**notes, "a.md": "# Trip\nWe saw an elephant"})
    prompt = "compose limericks concerning giraffes, zebras plus one elephant"

    assert not _paths(conn, prompt)
    (tmp_path / "b.md").write_text(
        "---\ntitle: The elephant\n---\nGrey", encoding="utf-8"
    )
    rebuild_index(conn, tmp_path)
    assert _paths(conn, prompt) == ["b.md"]


@pytest.mark.parametrize("prompt", ["", "  ?! ", "\0", "\ud800", '"', "zebra AND ("])
def test_a_prompt_without_a_known_word_gets_nothing(
    conn: IndexFile, prompt: str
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


def test_an_id_that_no_note_has_leaves_its_words(conn: IndexFile) -> None:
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
    conn: IndexFile,
) -> None:
    prompt = '#cooking "sourdough starter overnight" -#home how long for the bread?'

    assert _paths(conn, prompt)[0] == "personal/sourdough.md"


def test_a_rare_name_in_a_long_prompt_gives_its_note(
    conn: IndexFile,
) -> None:
    chat = "which neighbourhood suits grandparents walking slowly beside toddlers in "

    assert _paths(conn, chat + "Kyoto") == ["personal/japan-trip.md"]
    assert _paths(conn, chat + "**Kyoto**") == ["personal/japan-trip.md"]
    assert not _paths(conn, chat + "kyoto")
    # Where all is in capitals, none is a name.
    assert not _paths(conn, (chat + "Kyoto").upper())


def test_the_question_counts_before_and_after_a_long_paste(
    conn: IndexFile,
) -> None:
    paste = " ".join(f"0x{n:06x}" for n in range(MOST_WORDS * 5))
    question = "my ficus has yellow leaves, too much water?"

    for prompt in (f"{question} {paste}", f"{paste} {question}"):
        assert _paths(conn, prompt)[0] == "personal/houseplants.md"


def test_a_note_says_how_it_matched(conn: IndexFile) -> None:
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
