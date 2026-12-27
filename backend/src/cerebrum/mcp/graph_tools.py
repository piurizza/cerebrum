from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from cerebrum.graph.models import GraphResponse
from cerebrum.graph.service import (
    MAX_GRAPH_NODES,
    get_backlinks_page,
    get_graph_around,
    get_graph_overview,
)
from cerebrum.mcp.context import (
    INDEX_LAG_WARNING,
    CursorArg,
    PageLimit,
    VaultArg,
    refused_cursors,
    resolve_vault,
)
from cerebrum.mcp.lean import NOTE_LIST, note_list

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}


class PartOfGraph(GraphResponse):
    # Always there, so that an agent sees that nothing was left out.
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
        index = resolve_vault(app, vault, "read", indexed=True).index
        if path is None:
            graph, total = get_graph_overview(index, MAX_GRAPH_NODES)
        else:
            try:
                graph, total = get_graph_around(index, path, depth, MAX_GRAPH_NODES)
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
        output_schema=NOTE_LIST,
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_backlinks(
        path: str,
        limit: PageLimit = 100,
        cursor: CursorArg = None,
        vault: VaultArg = None,
    ) -> dict[str, Any]:
        index = resolve_vault(app, vault, "read", indexed=True).index
        with refused_cursors():
            return note_list(
                get_backlinks_page(index, path, limit=limit, cursor=cursor)
            )
