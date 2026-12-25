from __future__ import annotations

import sqlite3
from pathlib import PurePosixPath

from cerebrum.graph.models import GraphEdge, GraphNode, GraphResponse
from cerebrum.index.db import write_lock
from cerebrum.index.paging import NotePage, page_of_paths
from cerebrum.notes.models import NoteMeta
from cerebrum.notes.wikilinks import NoteLookup, name_key

# Most links a part of the graph shows. Notes that all link to each other
# have far more links than notes, and those would fill an agent's context.
MAX_PART_EDGES = 1_000
# Most notes the graph around a note shows, and get-graph shows of any.
# Enough to see how a vault hangs together; the whole graph of 10,000 notes
# would be a third of a million tokens to an agent.
MAX_GRAPH_NODES = 200


def _ghost_path(target: str) -> str:
    """Where an unresolved wikilink's ghost node goes: the note it would
    point at if created next to the vault root, like a broken markdown
    link's target path."""
    target = target.strip().strip("/")
    return target if target.lower().endswith(".md") else f"{target}.md"


def get_graph(conn: sqlite3.Connection) -> GraphResponse:
    # write_lock: this read races the filesystem watcher/backstop rescan's
    # sustained writes against the same shared connection -- see
    # index/db.py's write_lock docstring for the exact hazard
    # (sqlite3.InterfaceError) an unlocked read can hit here.
    with write_lock:
        note_rows = conn.execute("SELECT path, title FROM notes").fetchall()
        # DISTINCT: a note can have multiple links to the same target
        # (different link text/fragment) -- those are still one edge.
        link_rows = conn.execute(
            "SELECT DISTINCT source_path, target_path FROM links"
        ).fetchall()
        wikilink_rows = conn.execute(
            "SELECT DISTINCT source_path, target FROM wikilinks"
        ).fetchall()
    nodes = {
        row["path"]: GraphNode(path=row["path"], title=row["title"], exists=True)
        for row in note_rows
    }

    edge_keys = {(row["source_path"], row["target_path"]): None for row in link_rows}
    lookup = NoteLookup(nodes)
    for row in wikilink_rows:
        source = row["source_path"]
        resolved = lookup.resolve(source, row["target"])
        # Keyed like a markdown link and its wikilink twin, so a note
        # linking to the same target both ways is still one edge.
        edge_keys[(source, resolved or _ghost_path(row["target"]))] = None
    edges = [GraphEdge(source=source, target=target) for source, target in edge_keys]

    # A link may point at a note that doesn't exist yet — a valid "broken
    # link" (see SPEC.md). Surface it as a ghost node (exists=False) so the
    # frontend can render it distinctly instead of dropping the edge.
    for edge in edges:
        if edge.target not in nodes:
            nodes[edge.target] = GraphNode(
                path=edge.target, title=edge.target, exists=False
            )

    return GraphResponse(nodes=list(nodes.values()), edges=edges)


def _backlink_sources(conn: sqlite3.Connection, path: str) -> set[str]:
    """The paths of the notes that link to `path`; the caller holds
    `write_lock`."""
    sources = {
        row["source_path"]
        for row in conn.execute(
            "SELECT source_path FROM links WHERE target_path = ?", (path,)
        )
    }
    # Only wikilinks naming this note's file can point at it; resolve
    # each from its own note to see whether it really does.
    candidates = conn.execute(
        "SELECT source_path, target FROM wikilinks WHERE name_key = ?",
        (name_key(PurePosixPath(path).stem),),
    ).fetchall()
    if candidates:
        lookup = NoteLookup(
            row["path"] for row in conn.execute("SELECT path FROM notes")
        )
        sources.update(
            row["source_path"]
            for row in candidates
            if lookup.resolve(row["source_path"], row["target"]) == path
        )
    return sources


def get_backlinks(conn: sqlite3.Connection, path: str) -> list[NoteMeta]:
    with write_lock:
        sources = _backlink_sources(conn, path)
        return page_of_paths(conn, sources, limit=len(sources), cursor=None).notes


def get_backlinks_page(
    conn: sqlite3.Connection, path: str, *, limit: int | None, cursor: str | None
) -> NotePage:
    """`get_backlinks` a page at a time."""
    with write_lock:
        return page_of_paths(
            conn, _backlink_sources(conn, path), limit=limit, cursor=cursor
        )


def get_graph_around(
    conn: sqlite3.Connection, path: str, depth: int, max_nodes: int
) -> tuple[GraphResponse, int]:
    """The notes at most `depth` links from `path`, in either direction, and
    the links between them, with how many notes that is. Past `max_nodes` or
    `MAX_PART_EDGES`, the closest ones are kept, by path among equally close
    ones. Raises `KeyError` for a path that is neither a note nor linked to."""
    graph = get_graph(conn)
    neighbours = _neighbours(graph)
    seen = {path: None}
    if path not in neighbours:
        raise KeyError(path)
    ring = [path]
    for _ in range(depth):
        ring = sorted({near for at in ring for near in neighbours[at]} - seen.keys())
        seen.update(dict.fromkeys(ring))
    return _part_of(graph, list(seen), max_nodes), len(seen)


def get_graph_overview(
    conn: sqlite3.Connection, max_nodes: int
) -> tuple[GraphResponse, int]:
    """The whole graph, with how many notes it holds. Past `max_nodes`, the
    notes with the most links are kept; `MAX_PART_EDGES` can keep fewer."""
    graph = get_graph(conn)
    if len(graph.nodes) <= max_nodes and len(graph.edges) <= MAX_PART_EDGES:
        return graph, len(graph.nodes)
    neighbours = _neighbours(graph)
    ranked = sorted(neighbours, key=lambda path: (-len(neighbours[path]), path))
    return _part_of(graph, ranked, max_nodes), len(graph.nodes)


def _neighbours(graph: GraphResponse) -> dict[str, set[str]]:
    """Every node's path with those it links to or is linked from."""
    neighbours: dict[str, set[str]] = {node.path: set() for node in graph.nodes}
    for edge in graph.edges:
        neighbours[edge.source].add(edge.target)
        neighbours[edge.target].add(edge.source)
    return neighbours


def _part_of(graph: GraphResponse, paths: list[str], max_nodes: int) -> GraphResponse:
    """The first nodes of `paths`, in that order, and the edges between them:
    as many as `max_nodes` and `MAX_PART_EDGES` allow."""
    touching: dict[str, list[GraphEdge]] = {path: [] for path in paths}
    for edge in graph.edges:
        for end in {edge.source, edge.target} & touching.keys():
            touching[end].append(edge)
    kept: set[str] = set()
    edges: list[GraphEdge] = []
    for path in paths[:max_nodes]:
        among = kept | {path}
        added = [e for e in touching[path] if e.source in among and e.target in among]
        if len(edges) + len(added) > MAX_PART_EDGES:
            break
        kept.add(path)
        edges += added
    nodes = {node.path: node for node in graph.nodes}
    return GraphResponse(
        nodes=[nodes[path] for path in paths[: len(kept)]], edges=edges
    )
