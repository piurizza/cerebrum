"""Score search rules against a vault and a list of queries.

    uv run python scripts/search_replay.py <vault folder> <queries.jsonl>

Each line of the queries file is {"query": "...", "expected": "<note path>"},
optionally with "kind" (for example keyword, paraphrase, cross-language):
scores are then given per kind too. A query that no note answers has null for
"expected": the best score there is no hit at all. The vault is only read: the
index is built in memory. For each rule, prints how often the expected note is the
first hit, how often it is in the top 10, and how many queries found nothing.
`recall` is the rule of `POST /api/recall`, for whole prompts.

With `CEREBRUM_EMBEDDINGS_URL` set (Cerebrum's own embedder, or any
OpenAI-compatible endpoint), the in-memory index is embedded first and two
more rules are scored: `hybrid`, the search Cerebrum serves (keyword and
meaning fused), and `meaning-only`. Without it, or when the endpoint does not
answer, they are reported as skipped. A dev tool for tuning search, not part
of the product.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# The settings require these, and nothing here signs anything: the replay
# runs no server. Set only when the environment has none.
os.environ.setdefault(
    "AUTH_JWT_SECRET", "search-replay-runs-no-server-and-signs-no-sessions"
)
os.environ.setdefault(
    "AUTH_SETUP_TOKEN", "search-replay-runs-no-server-and-has-no-setup-step"
)

# pylint: disable=wrong-import-position

from cerebrum.index.db import connect_in_memory, search_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import PendingRenameCache, rebuild_index
from cerebrum.search import embeddings, hybrid, vectors
from cerebrum.search.embeddings import EmbeddingsUnavailableError
from cerebrum.search.recall import recall
from cerebrum.search.worker import EmbeddingWorker
from cerebrum.settings import VaultConfig
from cerebrum.vaults import VaultRuntime

# pylint: enable=wrong-import-position

Rule = Callable[[IndexFile, str], list[str]]

# (first hit, in the top 10, no hit at all)
Score = tuple[int, int, int]

ALL = "all"


@dataclass(frozen=True)
class Query:
    text: str
    expected: str
    kind: str = ALL


def _words(query: str) -> list[str]:
    return re.findall(r"\w+", query)


def _sql_rule(joiner: str, order: str) -> Rule:
    def run(index: IndexFile, query: str) -> list[str]:
        terms = _words(query)
        if not terms:
            return []
        with index.reading() as conn:
            rows = conn.execute(
                "SELECT n.path FROM notes_fts JOIN notes n ON n.id = notes_fts.rowid "
                "WHERE notes_fts MATCH ? ORDER BY " + order,
                (joiner.join(f"{t}*" for t in terms),),
            )
            return [row["path"] for row in rows]

    return run


def _keyword(index: IndexFile, query: str) -> list[str]:
    return [hit.path for hit in search_notes(index, query, limit=10)]


def _recall(index: IndexFile, query: str) -> list[str]:
    return [hit.path for hit in recall(index, query, 10)]


def _hybrid(index: IndexFile, query: str) -> list[str]:
    return [hit.path for hit in hybrid.search(index, query, limit=10)]


def _meaning_only(index: IndexFile, query: str) -> list[str]:
    vector = embeddings.embed_query(" ".join(_words(query)))
    return [
        path
        for path, _ in vectors.nearest_paths(index, vector, embeddings.model_id(), 10)
    ]


KEYWORD_RULES: dict[str, Rule] = {
    "all-words": _sql_rule(" AND ", "bm25(notes_fts)"),
    "any-word": _sql_rule(" OR ", "bm25(notes_fts)"),
    "keyword": _keyword,
    "recall": _recall,
}

MEANING_RULES: dict[str, Rule] = {
    "hybrid": _hybrid,
    "meaning-only": _meaning_only,
}


def load_queries(path: Path) -> list[Query]:
    queries = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            queries.append(
                Query(
                    str(item["query"]),
                    str(item["expected"] or ""),
                    str(item.get("kind", ALL)),
                )
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SystemExit(f"{path}:{number}: bad query line ({exc!r})") from exc
    return queries


def embed_index(index: IndexFile, vault: Path) -> str | None:
    """Embed every note of the in-memory index through the embedding worker,
    as the server would. Returns why it could not, or None when it did."""
    if not embeddings.configured():
        return "CEREBRUM_EMBEDDINGS_URL is not set"
    config = VaultConfig(
        name="replay",
        root=vault,
        index_path=Path(":memory:"),
        read_only=True,
        daily_note_folder="",
        templates_folder="",
        link_format="wikilink",
        home_note="",
        is_default=True,
        access_without_rule="read",
    )
    runtime = VaultRuntime(
        config=config,
        index=index,
        pending_renames=PendingRenameCache(30),
    )
    worker = EmbeddingWorker()
    worker.register(runtime)
    try:
        while worker.run_once():
            pass
        if worker.backoff_seconds:
            return "the embeddings endpoint did not answer"
    except EmbeddingsUnavailableError as exc:
        return str(exc)
    return None


def score(
    vault: Path, queries: list[Query]
) -> tuple[dict[str, dict[str, Score]], str | None]:
    """For each rule, the score over all queries (`ALL`) and per kind; and
    why the meaning rules were skipped, or None when they ran."""
    index = connect_in_memory()
    try:
        rebuild_index(index, vault)
        skipped = embed_index(index, vault)
        rules = dict(KEYWORD_RULES)
        if skipped is None:
            rules.update(MEANING_RULES)
        return {
            name: _score_rule(index, rule, queries) for name, rule in rules.items()
        }, skipped
    finally:
        index.close()


def _score_rule(index: IndexFile, rule: Rule, queries: list[Query]) -> dict[str, Score]:
    tally: dict[str, list[int]] = {}
    for query in queries:
        paths = rule(index, query.text)
        hit = (paths[:1] == [query.expected], query.expected in paths[:10], not paths)
        for kind in (ALL,) if query.kind == ALL else (ALL, query.kind):
            counts = tally.setdefault(kind, [0, 0, 0])
            for place, value in enumerate(hit):
                counts[place] += value
    return {kind: (c[0], c[1], c[2]) for kind, c in tally.items()}


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    vault, queries = Path(argv[1]), load_queries(Path(argv[2]))
    totals: dict[str, int] = {ALL: len(queries)}
    for query in queries:
        if query.kind != ALL:
            totals[query.kind] = totals.get(query.kind, 0) + 1
    results, skipped = score(vault, queries)
    for kind, total in totals.items():
        print(f"{kind} ({total} queries)")
        for name, by_kind in results.items():
            first, top10, empty = by_kind.get(kind, (0, 0, 0))
            print(f"  {name:13} first {first:>3}  top10 {top10:>3}  no hit {empty:>3}")
    if skipped is not None:
        print(f"hybrid and meaning-only skipped: {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
