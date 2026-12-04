from __future__ import annotations

from pathlib import Path

from cerebrum.settings import get_settings

# What a REST client is told when a write meets a missing vault folder.
VAULT_FOLDER_MISSING = "This vault's folder is missing, so nothing was written"


class VaultReadOnlyError(Exception):
    """A write was attempted on a vault configured read-only."""


class VaultFolderMissingError(Exception):
    """A write was attempted on a vault whose folder doesn't exist. Writing
    would create it -- inside the container, when a bind mount is missing
    -- so it is refused instead."""

    def __init__(self, message: str = VAULT_FOLDER_MISSING) -> None:
        super().__init__(message)


def ensure_vault_writable(vault_root: Path) -> None:
    """Called by every function that writes to a vault, with that vault's
    folder. Users never see this: the REST routes refuse first
    (`api/deps.py`'s `require_writable_vault`: 403 for a read-only vault,
    503 for a missing folder) and so does MCP (`resolve_vault`). It's the
    net for a write path that forgets both. Folders are compared resolved,
    so any spelling of a read-only vault's folder is refused. A missing
    folder is refused for every vault, never created."""
    root = vault_root.resolve()
    for config in get_settings().vault_configs():
        if config.read_only and config.root.resolve() == root:
            raise VaultReadOnlyError("This vault is read-only")
    if not root.is_dir():
        raise VaultFolderMissingError
