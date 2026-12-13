from __future__ import annotations

from pathlib import Path

from cerebrum.settings import get_settings

# What a REST client is told when a write meets a missing vault folder.
VAULT_FOLDER_MISSING = "This vault's folder is missing, so nothing was written"


class VaultReadOnlyError(Exception):
    """A write was attempted on a vault configured read-only."""


# What a client is told when a write that needs write access meets an
# account whose level is propose (R6, KTD6): the action needs write, and
# proposing changes is not available yet.
WRITE_ACCESS_REQUIRED = (
    "This needs write access to the vault. Your access there is propose, and "
    "proposing changes is not available yet, so nothing was written"
)


class WriteAccessRequiredError(VaultReadOnlyError):
    """A write that needs write access (a move, a task change, an upload)
    was attempted by an account that may only propose note changes. A
    `VaultReadOnlyError`, so a caller that only knows the refusal still
    refuses it; one that knows the difference gives the better message."""

    def __init__(self, message: str = WRITE_ACCESS_REQUIRED) -> None:
        super().__init__(message)


class VaultFolderMissingError(Exception):
    """A write was attempted on a vault whose folder doesn't exist. Writing
    would create it -- inside the container, when a bind mount is missing
    -- so it is refused instead."""

    def __init__(self, message: str = VAULT_FOLDER_MISSING) -> None:
        super().__init__(message)


def ensure_vault_writable(vault_root: Path) -> None:
    """Called by every function that writes to a vault, with that vault's
    folder. Users rarely see this: the REST routes refuse first
    (`api/deps.py`'s `require_writable_vault`: 403 for a read-only vault,
    503 for a missing folder) and so does MCP (`resolve_vault`), both
    through `vaults.check_writable`. It's the net for a write path that
    forgets both, and for a folder that vanishes after that check. Folders
    are compared resolved, so any spelling of a read-only vault's folder
    is refused.

    A missing folder is refused, never created -- except the main
    vault's, which the write recreates (the write itself makes the
    folders it needs), as a single-vault install always has."""
    root = vault_root.resolve()
    configs = get_settings().vault_configs()
    for config in configs:
        if config.read_only and config.root.resolve() == root:
            raise VaultReadOnlyError("This vault is read-only")
    # `vault_configs()` lists the main vault first.
    if not root.is_dir() and root != configs[0].root.resolve():
        raise VaultFolderMissingError
