from __future__ import annotations

from fastapi import FastAPI
from fastmcp import FastMCP

from cerebrum.graph.models import GraphResponse
from cerebrum.graph.service import get_backlinks as get_backlinks_from_graph
from cerebrum.graph.service import get_graph as get_graph_from_service
from cerebrum.mcp.context import INDEX_LAG_WARNING, VaultArg, resolve_vault
from cerebrum.notes.models import NoteMeta

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}


def register_graph_tools(mcp: FastMCP, app: FastAPI) -> None:
    """Register `get-graph` and `get-backlinks` (R2) against `mcp`, closing
    over `app` (KTD8) to reach each call's vault (`resolve_vault`) the way
    REST routes reach theirs. Split from `notes_tools.py` to mirror the existing
    `api/notes.py` vs. `api/graph.py` split."""

    @mcp.tool(
        name="get-graph",
        description=(
            "Call this to get the whole-vault link graph: notes as nodes, "
            "links (markdown or [[wikilink]]) as edges, plus 'ghost' nodes "
            f"for links to missing notes. Large on a big vault. {INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_graph(vault: VaultArg = None) -> GraphResponse:
        return get_graph_from_service(
            resolve_vault(app, vault, "read", indexed=True).conn
        )

    @mcp.tool(
        name="get-backlinks",
        description=(
            "Call this to find the notes that link to a note (by path), "
            f"with their metadata, not content. {INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_backlinks(path: str, vault: VaultArg = None) -> list[NoteMeta]:
        return get_backlinks_from_graph(
            resolve_vault(app, vault, "read", indexed=True).conn, path
        )
