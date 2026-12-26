from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastmcp import FastMCP
from mcp.types import ServerCapabilities

from cerebrum import __version__
from cerebrum.mcp.auth import SharedFunctionTokenVerifier
from cerebrum.mcp.context import (
    AnswerLimit,
    OneVaultServer,
    ProposalTools,
    RefusedCalls,
    offers_writes,
    vault_set_can_change,
)
from cerebrum.mcp.graph_tools import register_graph_tools
from cerebrum.mcp.notes_tools import register_notes_tools
from cerebrum.mcp.proposal_tools import PROPOSAL_TOOLS, register_proposal_tools
from cerebrum.mcp.task_tools import register_task_tools
from cerebrum.mcp.tool_sets import ToolSets
from cerebrum.mcp.vault_tools import register_vault_tools
from cerebrum.settings import get_settings

# What the agent is told on connecting (R7): how to recall from the vault.
SEARCH_INSTRUCTIONS = (
    "To recall something from the vault, call search-notes with a few "
    "distinctive keywords, not a full sentence. Read the best hit with "
    "get-note, with its `section` if it has one, and answer from it. Only the "
    "10 best hits come back; if they look off, search again with different words."
)
# The same with search by meaning on: a short phrase in any language finds
# notes worded otherwise, so keywords are no longer required.
MEANING_SEARCH_INSTRUCTIONS = (
    "To recall something from the vault, call search-notes with a short "
    "phrase or a few keywords, in any language: it matches by meaning too. "
    "Read the best hit with get-note, with its `section` if it has one, and "
    "answer from it. Only the 10 best "
    "hits come back; if they look off, search again with different words."
)


def create_mcp_server(app: FastAPI) -> FastMCP:
    """Build the FastMCP instance mounted under `/api/mcp` (KTD2).

    A factory rather than a module-level singleton, mirroring `create_app()`,
    so tests can construct a fresh instance per test the way `conftest.py`'s
    `client` fixture already rebuilds `create_app()`. Takes `app` so tool
    registration can close over it (KTD8) to reach the vault registry
    (`app.state.vaults`) at call time, as REST routes reach a vault via
    `api/deps.py`'s `get_vault`.

    Which tools are offered, their link guidance and how their `vault`
    argument is described depend on the vaults the settings describe, and
    on whether a base folder lets more appear (KTD14) -- read here because
    the registry itself is only built when the lifespan starts. Changing
    them needs a restart.
    """
    settings = get_settings()
    configs = settings.vault_configs()
    verifier = SharedFunctionTokenVerifier(app=app)
    instructions = (
        MEANING_SEARCH_INSTRUCTIONS
        if settings.mcp_search_by_meaning
        else SEARCH_INSTRUCTIONS
    )
    mcp = FastMCP(
        name=settings.app_name,
        # Unset, the library reports its own version as the server's.
        version=__version__,
        auth=verifier,
        instructions=instructions,
    )
    _hide_what_is_empty(mcp)
    mcp.add_middleware(RefusedCalls(app))
    mcp.add_middleware(ToolSets(settings.mcp_search_by_meaning))
    register_vault_tools(mcp, app, configs)
    register_notes_tools(mcp, app, configs)
    register_graph_tools(mcp, app)
    register_task_tools(mcp, app, configs)
    if offers_writes(configs):
        register_proposal_tools(mcp, app)
        mcp.add_middleware(ProposalTools(app, PROPOSAL_TOOLS))
    mcp.add_middleware(AnswerLimit())
    if len(configs) < 2 and not vault_set_can_change():
        mcp.add_middleware(OneVaultServer(app))
    return mcp


def _hide_what_is_empty(mcp: FastMCP) -> None:
    """Don't say there are resources and prompts, of which there are none: a
    client would ask for both lists. One that asks all the same gets them, empty."""
    lowlevel = mcp._mcp_server  # noqa: SLF001  # pylint: disable=protected-access
    capabilities = lowlevel.get_capabilities

    def without_empty(*args: Any, **options: Any) -> ServerCapabilities:
        told = capabilities(*args, **options)
        return told.model_copy(update={"resources": None, "prompts": None})

    lowlevel.get_capabilities = without_empty  # type: ignore[method-assign]
