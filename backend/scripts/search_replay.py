"""Score search matching rules against a vault and a list of queries.

    uv run python scripts/search_replay.py <vault folder> <queries.jsonl>

Each line of the queries file is {"query": "...", "expected": "<note path>"}.
The vault is only read: the index is built in memory. Prints, for each rule,
how often the expected note is the first hit and how often it is in the top
10. A dev tool for tuning search, not part of the product.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from cerebrum.index.db import connect_in_memory, search_notes
from cerebrum.index.indexer import rebuild_index

Rule = Callable[[sqlite3.Connection, str], list[str]]


def _words(query: str) -> list[str]:
    return re.findall(r"\w+", query)


def _sql_rule(joiner: str, order: str) -> Rule:
    def run(conn: sqlite3.Connection, query: str) -> list[str]:
        terms = _words(query)
        if not terms:
            return []
        rows = conn.execute(
            "SELECT n.path FROM notes_fts JOIN notes n ON n.id = notes_fts.rowid "
            "WHERE notes_fts MATCH ? ORDER BY " + order,
            (joiner.join(f"{t}*" for t in terms),),
        )
        return [row["path"] for row in rows]

    return run


def _current(conn: sqlite3.Connection, query: str) -> list[str]:
    return [hit.path for hit in search_notes(conn, query)]


RULES: dict[str, Rule] = {
    "all-words": _sql_rule(" AND ", "bm25(notes_fts)"),
    "any-word": _sql_rule(" OR ", "bm25(notes_fts)"),
    "any-word-weighted": _current,
}


def load_queries(path: Path) -> list[tuple[str, str]]:
    queries = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            queries.append((str(item["query"]), str(item["expected"])))
        except (ValueError, KeyError, TypeError) as exc:
            raise SystemExit(f"{path}:{number}: bad query line ({exc!r})") from exc
    return queries


def score(
    vault: Path, queries: list[tuple[str, str]]
) -> dict[str, tuple[int, int, int]]:
    """For each rule: queries whose expected note is first, in the top 10,
    and that found nothing."""
    conn = connect_in_memory()
    rebuild_index(conn, vault)
    results = {}
    for name, rule in RULES.items():
        first = top10 = empty = 0
        for query, expected in queries:
            paths = rule(conn, query)
            first += paths[:1] == [expected]
            top10 += expected in paths[:10]
            empty += not paths
        results[name] = (first, top10, empty)
    conn.close()
    return results


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    vault, queries = Path(argv[1]), load_queries(Path(argv[2]))
    total = len(queries)
    for name, (first, top10, empty) in score(vault, queries).items():
        print(f"{name:20} first {first}/{total}  top10 {top10}/{total}  no hit {empty}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
