from __future__ import annotations

from pathlib import Path

from cerebrum.settings import get_settings


class VaultReadOnlyError(Exception):
    """A write was attempted on a vault configured read-only."""


def ensure_vault_writable(vault_root: Path) -> None:
    """Called by every function that writes to a vault, with that vault's
    folder. Users never see this: the REST routes refuse with a 403 first
    (`api/deps.py`) and MCP write tools aren't registered. It's the net for
    a write path that forgets both. Folders are compared resolved, so any
    spelling of a read-only vault's folder is refused."""
    root = vault_root.resolve()
    for config in get_settings().vault_configs():
        if config.read_only and config.root.resolve() == root:
            raise VaultReadOnlyError("This vault is read-only")
