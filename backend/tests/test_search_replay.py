from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
_FIXTURES = Path(__file__).parent / "fixtures" / "search_replay"
_spec = importlib.util.spec_from_file_location(
    "search_replay", _ROOT / "scripts" / "search_replay.py"
)
assert _spec is not None and _spec.loader is not None
search_replay = importlib.util.module_from_spec(_spec)
sys.modules["search_replay"] = search_replay
_spec.loader.exec_module(search_replay)


def test_any_word_scores_at_least_as_well_as_all_words_on_the_demo_vault() -> None:
    queries = search_replay.load_queries(_FIXTURES / "queries.jsonl")

    scores = search_replay.score(_FIXTURES / "vault", queries)

    assert scores["any-word"][1] >= scores["all-words"][1]
    assert scores["any-word-weighted"][1] >= scores["any-word"][1]
    assert scores["any-word-weighted"][1] > scores["all-words"][1]


def test_a_malformed_query_line_fails_naming_its_line(tmp_path: Path) -> None:
    queries = tmp_path / "q.jsonl"
    queries.write_text('{"query": "a", "expected": "a.md"}\nnot json\n')

    with pytest.raises(SystemExit, match=r"q\.jsonl:2"):
        search_replay.load_queries(queries)


def test_the_replay_does_not_change_the_vault() -> None:
    vault = _FIXTURES / "vault"
    before = sorted((p.name, p.stat().st_mtime) for p in vault.rglob("*"))

    search_replay.score(vault, [("garden", "garden.md")])

    assert sorted((p.name, p.stat().st_mtime) for p in vault.rglob("*")) == before
    assert not (vault / ".cerebrum").exists()
