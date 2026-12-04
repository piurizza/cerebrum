from __future__ import annotations

import sqlite3
from typing import Annotated, Literal, cast

from fastapi import FastAPI
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from cerebrum.accounts.vault_access import vault_role
from cerebrum.settings import LinkFormat, VaultConfig
from cerebrum.vaults import VaultRuntime

INDEX_LAG_WARNING = (
    "Reads from the search index, which can lag slightly behind a just-completed write."
)

# The `vault` argument every vault-scoped tool takes.
VaultArg = Annotated[
    str | None,
    Field(
        description=(
            "The vault to use, by name as list-vaults gives it. Leave it out "
            "for the main vault."
        )
    ),
]

_LINK_GUIDANCE: dict[LinkFormat, str] = {
    "markdown": (
        "Link to other notes with markdown links to their path relative to "
        "this note, e.g. [Shown text](other-note.md); write a space in the "
        "path as %20, e.g. [Plan](My%20Plan.md). [[wikilinks]] also work."
    ),
    "wikilink": (
        "Link to other notes with wikilinks by file name, not title: "
        "[[file-name]] or [[file-name|Shown text]]; add a folder only when "
        "two notes share a name ([[folder/file-name]]). Markdown links to a "
        ".md path also work."
    ),
}
_MIXED_LINK_GUIDANCE = (
    "Link to other notes in the form the vault prefers -- list-vaults gives "
    "each vault's link_format. 'markdown': links to the path relative to "
    "this note, e.g. [Shown text](other-note.md), a space written as %20. "
    "'wikilink': [[file-name]] or [[file-name|Shown text]], by file name, "
    "not title. Either form works in every vault."
)


def get_auth_db(app: FastAPI) -> sqlite3.Connection:
    """The accounts database (`app.state.auth_db`), reached through
    closure capture (KTD8): FastMCP tool functions and its token verifier
    are plain callables, not FastAPI endpoints, so they have no access to
    `Depends()`-injected values the way REST routes do via `api/deps.py`."""
    return cast(sqlite3.Connection, app.state.auth_db)


def caller_id() -> str | None:
    """The account the current MCP call is made as: the subject
    `SharedFunctionTokenVerifier` put in the verified bearer token, never
    anything the caller passes as a tool argument. `None` outside an
    authenticated request. FastMCP runs the sync tools in a worker thread,
    and the token still reaches them there (`test_mcp_auth.py` proves it
    over the mounted HTTP app)."""
    token = get_access_token()
    return token.client_id if token is not None else None


def require_caller() -> str:
    """The calling account (`caller_id`), or a refusal without one."""
    user_id = caller_id()
    if user_id is None:
        raise ToolError("Not authenticated")
    return user_id


def resolve_vault(
    app: FastAPI, name: str | None, need: Literal["read", "write"]
) -> VaultRuntime:
    """The vault a tool call addresses -- `name`, or the main vault when
    it is left out -- after checking the caller may use it the way `need`
    asks. The MCP counterpart of `api/deps.py`'s `get_vault_access`, and
    like it decided by `vault_role`, the one access rule.

    An unknown vault and one the caller may not use fail with the same
    message, so an account learns no names of vaults it can't use. A
    write to a vault whose folder is missing is refused."""
    user_id = require_caller()
    vaults: dict[str, VaultRuntime] = app.state.vaults
    runtime = vaults.get(name or app.state.default_vault)
    role = vault_role(get_auth_db(app), user_id, runtime.config) if runtime else None
    if runtime is None or role is None:
        raise ToolError(
            f"No vault named '{name}'; call list-vaults to see the vaults you can use"
        )
    if need == "write" and role != "write":
        raise ToolError(
            f"The vault '{runtime.config.name}' is read-only; nothing was written"
        )
    if need == "write" and not runtime.config.root.is_dir():
        # Never created on write: see `read_only.py`'s
        # `VaultFolderMissingError`.
        raise ToolError(
            f"The vault '{runtime.config.name}' has no folder right now; "
            "nothing was written"
        )
    return runtime


def offers_writes(configs: list[VaultConfig]) -> bool:
    """Whether the write tools are offered: when at least one vault can be
    written. A single read-only vault gets only the read tools, so
    `tools/list` never offers an agent a write it would always be refused;
    otherwise `resolve_vault` refuses a read-only target per call."""
    return any(not config.read_only for config in configs)


def link_guidance(configs: list[VaultConfig]) -> str:
    """How the note-writing tools tell an assistant to write links: the
    vaults' link format when they all agree, otherwise a pointer to
    list-vaults, which gives each vault's."""
    formats = {config.link_format for config in configs}
    if len(formats) == 1:
        return _LINK_GUIDANCE[formats.pop()]
    return _MIXED_LINK_GUIDANCE
