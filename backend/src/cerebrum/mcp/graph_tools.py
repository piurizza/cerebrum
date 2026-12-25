from __future__ import annotations

from typing import Annotated

from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from cerebrum.graph.models import GraphResponse
from cerebrum.graph.service import (
    get_backlinks_page,
    get_graph_around,
    get_graph_overview,
)
from cerebrum.mcp.context import (
    INDEX_LAG_WARNING,
    CursorArg,
    NoteList,
    PageLimit,
    VaultArg,
    note_list,
    refused_cursors,
    resolve_vault,
)

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}

# Most notes get-graph shows. Enough to see how a vault hangs together; the
# whole graph of 10,000 notes would be a third of a million tokens.
MAX_GRAPH_NODES = 200


class PartOfGraph(GraphResponse):
    # None when nothing was left out; otherwise what was, and how to ask
    # for less.
    truncated: str | None


def _left_out(shown: int, total: int, path: str | None, depth: int) -> str | None:
    if shown == total:
        return None
    if path is None:
        return (
            f"{shown} of {total} notes, the ones with the most links; pass "
            "`path` for the surroundings of one note"
        )
    # At depth 1 there is no lower one to try.
    narrower = "lower `depth`, or " if depth > 1 else ""
    return (
        f"{shown} of {total} notes, the closest ones; {narrower}page through "
        "the notes that link to one with get-backlinks, and see a note's own "
        "links with get-note"
    )


def register_graph_tools(mcp: FastMCP, app: FastAPI) -> None:
    """Register `get-graph` and `get-backlinks` (R2) against `mcp`, closing
    over `app` (KTD8) to reach each call's vault (`resolve_vault`) the way
    REST routes reach theirs. Split from `notes_tools.py` to mirror the existing
    `api/notes.py` vs. `api/graph.py` split."""

    @mcp.tool(
        name="get-graph",
        description=(
            "Call this to see how notes are linked: notes as nodes, links "
            "(markdown or [[wikilink]]) as edges, plus 'ghost' nodes for "
            "links to missing notes. With `path`, the notes up to `depth` "
            "links from that one; without, the whole vault. At most "
            f"{MAX_GRAPH_NODES} notes: `truncated` says what is left out. "
            f"{INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_graph(
        path: str | None = None,
        depth: Annotated[int, Field(ge=1, le=3)] = 1,
        vault: VaultArg = None,
    ) -> PartOfGraph:
        conn = resolve_vault(app, vault, "read", indexed=True).conn
        if path is None:
            graph, total = get_graph_overview(conn, MAX_GRAPH_NODES)
        else:
            try:
                graph, total = get_graph_around(conn, path, depth, MAX_GRAPH_NODES)
            except KeyError as exc:
                raise ToolError(f"No note exists at '{path}'") from exc
        return PartOfGraph(
            nodes=graph.nodes,
            edges=graph.edges,
            truncated=_left_out(len(graph.nodes), total, path, depth),
        )

    @mcp.tool(
        name="get-backlinks",
        description=(
            "Call this to find the notes that link to a note (by path), "
            f"with their metadata, not content, by path. {INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_backlinks(
        path: str,
        limit: PageLimit = 100,
        cursor: CursorArg = None,
        vault: VaultArg = None,
    ) -> NoteList:
        conn = resolve_vault(app, vault, "read", indexed=True).conn
        with refused_cursors():
            return note_list(get_backlinks_page(conn, path, limit=limit, cursor=cursor))
