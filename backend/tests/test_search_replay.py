from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

from cerebrum.settings import get_settings
from tests.test_embeddings import (  # noqa: F401  # pylint: disable=unused-import
    _embeddings_env,
)

_ROOT = Path(__file__).parent.parent
_FIXTURES = Path(__file__).parent / "fixtures" / "search_replay"
_spec = importlib.util.spec_from_file_location(
    "search_replay", _ROOT / "scripts" / "search_replay.py"
)
assert _spec is not None and _spec.loader is not None
search_replay = importlib.util.module_from_spec(_spec)
sys.modules["search_replay"] = search_replay
_spec.loader.exec_module(search_replay)

# The quality gate (U6) talks to a real embeddings endpoint, so it runs only
# where one is named, e.g. Cerebrum's own embedder started locally:
#   CEREBRUM_REPLAY_EMBEDDINGS_URL=http://127.0.0.1:18765 uv run pytest ...
_REPLAY_URL = os.environ.get("CEREBRUM_REPLAY_EMBEDDINGS_URL", "")


def _queries() -> list[object]:
    return list(search_replay.load_queries(_FIXTURES / "queries.jsonl"))


def test_any_word_scores_at_least_as_well_as_all_words_on_the_demo_vault() -> None:
    scores, _ = search_replay.score(_FIXTURES / "vault", _queries())

    top10 = {name: by_kind["all"][1] for name, by_kind in scores.items()}
    assert top10["any-word"] >= top10["all-words"]
    assert top10["keyword"] > top10["all-words"]


def test_without_an_endpoint_the_meaning_rules_are_skipped_and_said_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    scores, skipped = search_replay.score(_FIXTURES / "vault", _queries())

    assert set(scores) == {"all-words", "any-word", "keyword", "recall"}
    assert skipped == "CEREBRUM_EMBEDDINGS_URL is not set"

    search_replay.main(
        ["replay", str(_FIXTURES / "vault"), str(_FIXTURES / "queries.jsonl")]
    )
    assert "hybrid and meaning-only skipped" in capsys.readouterr().out


def test_scores_are_given_per_kind() -> None:
    scores, _ = search_replay.score(_FIXTURES / "vault", _queries())

    assert set(scores["keyword"]) == {"all", "keyword", "paraphrase", "cross-language"}
    # Every exact query finds its note first by keyword alone.
    first, top10, _ = scores["keyword"]["keyword"]
    assert first == top10 == 15


def test_a_query_line_without_a_kind_counts_in_all_only(tmp_path: Path) -> None:
    queries = tmp_path / "q.jsonl"
    queries.write_text('{"query": "lasagne", "expected": "personale/lasagne.md"}\n')

    scores, _ = search_replay.score(
        _FIXTURES / "vault", search_replay.load_queries(queries)
    )

    assert scores["keyword"] == {"all": (1, 1, 0)}


def test_a_malformed_query_line_fails_naming_its_line(tmp_path: Path) -> None:
    queries = tmp_path / "q.jsonl"
    queries.write_text('{"query": "a", "expected": "a.md"}\nnot json\n')

    with pytest.raises(SystemExit, match=r"q\.jsonl:2"):
        search_replay.load_queries(queries)


def test_the_replay_does_not_change_the_vault() -> None:
    vault = _FIXTURES / "vault"
    before = sorted((p.name, p.stat().st_mtime) for p in vault.rglob("*"))

    search_replay.score(vault, [search_replay.Query("lasagne", "personale/lasagne.md")])

    assert sorted((p.name, p.stat().st_mtime) for p in vault.rglob("*")) == before
    assert not (vault / ".cerebrum").exists()


@pytest.mark.skipif(not _REPLAY_URL, reason="CEREBRUM_REPLAY_EMBEDDINGS_URL not set")
def test_hybrid_beats_keyword_on_the_demo_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plan's quality gate: hybrid is at least as good as keyword search
    on every kind of query, and strictly better on the paraphrased and the
    cross-language ones."""
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", _REPLAY_URL)
    get_settings.cache_clear()

    scores, skipped = search_replay.score(_FIXTURES / "vault", _queries())

    assert skipped is None
    for kind in ("all", "keyword", "paraphrase", "cross-language"):
        assert scores["hybrid"][kind][1] >= scores["keyword"][kind][1], kind
        assert scores["hybrid"][kind][0] >= scores["keyword"][kind][0], kind
    for kind in ("paraphrase", "cross-language"):
        assert scores["hybrid"][kind][1] > scores["keyword"][kind][1], kind
    # AE1: the Italian postmortem is the first hit for "deploy fails".
    ae1, _ = search_replay.score(
        _FIXTURES / "vault",
        [search_replay.Query("deploy fails", "ingegneria/rilascio-fallito.md")],
    )
    assert ae1["hybrid"]["all"][0] == 1
