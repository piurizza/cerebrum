from __future__ import annotations

from fastapi import FastAPI
from fastmcp import FastMCP

from cerebrum.api.vaults import VaultInfo, vaults_for
from cerebrum.mcp.context import get_auth_db, require_caller
from cerebrum.settings import VaultConfig

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}


def register_vault_tools(
    mcp: FastMCP, app: FastAPI, configs: list[VaultConfig]
) -> None:
    """Register `list-vaults` when the server serves more than one vault.
    With only one there is nothing to choose, and the tool list stays the
    one a single-vault install has always offered."""
    if len(configs) < 2:
        return

    @mcp.tool(
        name="list-vaults",
        description=(
            "Call this to see the vaults you can use, to pass one's name as "
            "another tool's `vault`. Tools left without `vault` use the main "
            "vault (is_default). Returns each vault's name, whether you may "
            "only read it, the link_format its notes use ('markdown' or "
            "'wikilink'), and ok false when its folder is missing."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def list_vaults() -> list[VaultInfo]:
        # The same answer as `GET /api/vaults`, filtered by `vault_role`.
        return vaults_for(get_auth_db(app), require_caller(), app.state.vaults)
