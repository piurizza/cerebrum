from __future__ import annotations

from fastapi import APIRouter, Depends

from cerebrum.api.deps import get_vault
from cerebrum.graph.models import GraphResponse
from cerebrum.graph.service import get_backlinks, get_graph
from cerebrum.notes.models import NoteMeta
from cerebrum.vaults import VaultRuntime

router = APIRouter()


@router.get("/graph", response_model=GraphResponse)
def graph_endpoint(vault: VaultRuntime = Depends(get_vault)) -> GraphResponse:
    return get_graph(vault.conn)


@router.get("/notes/{path:path}/backlinks", response_model=list[NoteMeta])
def backlinks_endpoint(
    path: str, vault: VaultRuntime = Depends(get_vault)
) -> list[NoteMeta]:
    return get_backlinks(vault.conn, path)
