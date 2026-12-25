from __future__ import annotations

from fastapi import FastAPI
from fastmcp import FastMCP

from cerebrum.api.vaults import VaultInfo, vaults_for
from cerebrum.mcp.context import get_auth_db, require_caller, vault_set_can_change
from cerebrum.settings import VaultConfig

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}


def register_vault_tools(
    mcp: FastMCP, app: FastAPI, configs: list[VaultConfig]
) -> None:
    """Register `list-vaults` when the server serves more than one vault,
    or can come to (a base folder is set, KTD14). With only one and no
    way to add more there is nothing to choose, and the tool list stays
    the one a single-vault install has always offered."""
    if len(configs) < 2 and not vault_set_can_change():
        return

    @mcp.tool(
        name="list-vaults",
        description=(
            "Call this to list the vaults you can use, to pass a name as "
            "another tool's `vault` (the main vault, is_default, is the "
            "default). Gives each one's role (read, propose, write, "
            "maintainer or owner), link_format, ok false when its "
            "folder is missing (writes refused), and note_problems, how many "
            "notes need repair."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def list_vaults() -> list[VaultInfo]:
        # The same answer as `GET /api/vaults`, filtered by `vault_role`.
        return vaults_for(get_auth_db(app), require_caller(), app.state.vaults)
