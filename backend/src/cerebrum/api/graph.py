from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from cerebrum.api.deps import get_vault, refuse_unknown_query
from cerebrum.api.errors import Refusal
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    LimitParam,
    set_next_cursor,
)
from cerebrum.graph.models import GraphResponse
from cerebrum.graph.service import (
    MAX_GRAPH_NODES,
    MAX_PART_EDGES,
    get_backlinks_page,
    get_graph,
    get_graph_around,
)
from cerebrum.notes.models import NoteMeta
from cerebrum.vaults import VaultRuntime

router = APIRouter()


@router.get(
    "/graph", response_model=GraphResponse, dependencies=[Depends(refuse_unknown_query)]
)
def graph_endpoint(
    path: str | None = Query(
        None,
        description=(
            f"Only the notes around this one, at most {MAX_GRAPH_NODES} with "
            f"{MAX_PART_EDGES} links; `truncated` says when there are more. "
            "Without it, the whole vault."
        ),
    ),
    depth: int | None = Query(
        None,
        ge=1,
        le=3,
        description="With `path`: how many links away to go. 1 unless given.",
    ),
    vault: VaultRuntime = Depends(get_vault),
) -> GraphResponse:
    if path is None:
        if depth is not None:
            raise HTTPException(status_code=422, detail="`depth` needs a `path`")
        return get_graph(vault.index)
    try:
        graph, total = get_graph_around(vault.index, path, depth or 1, MAX_GRAPH_NODES)
    except KeyError as exc:
        raise Refusal(404, "Note not found", "note_not_found") from exc
    if len(graph.nodes) < total:
        # At depth 1 there is no lower one to try.
        narrower = "lower `depth`, or " if (depth or 1) > 1 else ""
        graph.truncated = (
            f"{len(graph.nodes)} of {total} notes, the closest ones; {narrower}"
            "page through the notes that link to one with "
            "`/notes/{path}/backlinks`, and see a note's own links by reading it"
        )
    return graph


@router.get(
    "/notes/{path:path}/backlinks",
    response_model=list[NoteMeta],
    responses=NEXT_CURSOR_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
def backlinks_endpoint(
    path: str,
    response: Response,
    limit: LimitParam = None,
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[NoteMeta]:
    page = get_backlinks_page(vault.index, path, limit=limit, cursor=cursor)
    set_next_cursor(response, page.next_cursor)
    return page.notes
