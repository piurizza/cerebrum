from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from cerebrum.accounts.vault_access import at_least
from cerebrum.api.deps import get_vault_access
from cerebrum.settings_store import current_settings
from cerebrum.vaults import VaultAccess

router = APIRouter()


class VaultSettings(BaseModel):
    daily_note_folder: str
    templates_folder: str
    link_format: Literal["markdown", "wikilink"]
    # Path of the note to open at the vault's front address; "" when the
    # vault has none and the tag browser is the front page.
    home_note: str
    # The date format of a new daily note's heading; "" for the full date.
    daily_heading: str
    # True when the server refuses every note and attachment write to this
    # caller in this vault (a read-only vault, or read access); the web app
    # hides its write controls. An account that may propose can still do that.
    read_only: bool


@router.get("/vault-settings", response_model=VaultSettings)
def get_vault_settings(
    access: VaultAccess = Depends(get_vault_access),
) -> VaultSettings:
    """Server-side vault conventions the web app needs, already normalized
    (no leading/trailing slashes, never empty), and the link form the
    editor's `[[` picker inserts, and whether the caller may only read the
    vault. They are the vault's effective preferences: what an admin or
    maintainer saved in the app, laid under the server's environment
    (`settings_store.py`), served from memory."""
    prefs = current_settings().for_name(access.runtime.config.name)
    return VaultSettings(
        daily_heading=prefs.daily_heading.value,
        daily_note_folder=prefs.daily_note_folder.value,
        templates_folder=prefs.templates_folder.value,
        link_format=prefs.link_format.value,
        home_note=prefs.home_note.value,
        read_only=not at_least(access.role, "propose"),
    )
