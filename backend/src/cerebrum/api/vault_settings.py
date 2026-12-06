from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cerebrum.api.deps import get_vault_access
from cerebrum.vaults import VaultAccess

router = APIRouter()


class VaultSettings(BaseModel):
    daily_note_folder: str
    templates_folder: str
    link_format: Literal["markdown", "wikilink"]
    # Path of the note to open at the vault's front address; "" when the
    # vault has none and the tag browser is the front page.
    home_note: str
    # True when the server refuses every note and attachment write to this
    # vault (a read-only vault); the web app hides its write controls.
    read_only: bool


@router.get("/vault-settings", response_model=VaultSettings)
def get_vault_settings(
    access: VaultAccess = Depends(get_vault_access),
) -> VaultSettings:
    """Server-side vault conventions the web app needs, already normalized
    by `Settings` (no leading/trailing slashes, never empty), and the link
    form the editor's `[[` picker inserts, and whether the caller may only
    read the vault."""
    config = access.runtime.config
    return VaultSettings(
        daily_note_folder=config.daily_note_folder,
        templates_folder=config.templates_folder,
        link_format=config.link_format,
        home_note=config.home_note,
        read_only=access.role != "write",
    )
