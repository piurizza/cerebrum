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
            "Call this to see the vaults you can use, to pass one's name as "
            "another tool's `vault`. Tools left without `vault` use the main "
            "vault (is_default). Returns each vault's name, your role in it "
            "('write', or 'read' when you may only read it; read_only says "
            "the same), the link_format its notes use ('markdown' or "
            "'wikilink'), and ok false when its folder is missing, which "
            "refuses writes."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def list_vaults() -> list[VaultInfo]:
        # The same answer as `GET /api/vaults`, filtered by `vault_role`.
        return vaults_for(get_auth_db(app), require_caller(), app.state.vaults)
