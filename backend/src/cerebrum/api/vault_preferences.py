"""A vault's note preferences, edited in the app (R2-R5, R9; KTD2, KTD5, KTD9,
KTD10): its daily-note folder, templates folder, link format and home note.

Anyone who can read the vault sees the effective values and where each came
from, since the web app needs them to render and create notes. Changing them
is for a person who maintains or owns the vault, or an admin -- never an
agent's token, even one that carries an admin flag, and never a read-only
token. The management level is the one the access routes use, so a
maintainer of a vault served read-only may edit them: that cap limits notes,
not who manages the vault."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import require_vault_id
from cerebrum.api.deps import get_auth_db, get_caller
from cerebrum.api.errors import Refusal
from cerebrum.api.setting_fields import (
    LinkFormatSetting,
    StringSetting,
    link_format_setting,
    record_changes,
    refuse_locked,
    stored_changes,
    string_setting,
)
from cerebrum.api.vault_access_owner import managed_vault
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.preference_rules import (
    clean_daily_heading,
    clean_home_note,
    clean_vault_folder,
)
from cerebrum.settings import (
    LinkFormat,
)
from cerebrum.settings_store import (
    EffectiveSettings,
    StoredVault,
    VaultPreferences,
    apply_effective_settings,
    current_settings,
    read_stored_settings,
    resolve_effective_settings,
)
from cerebrum.vaults import VaultRuntime, caller_role, management_role

router = APIRouter()

_VAULT_NOT_FOUND = "Vault not found"
# The longest file name common file systems hold, and a path length that leaves
# room for the vault's own folder and the note's name.
MAX_NAME_BYTES = 255
MAX_PATH_BYTES = 1024
MAINTAINER_REQUIRED = "Only a maintainer of this vault can change its preferences"


class VaultPreferencesView(BaseModel):
    """What applies in one vault now, each field with where it came from.
    `home_note` is `""` when the vault opens on the tag browser, and
    `daily_heading` is `""` when a daily note starts with the full date."""

    daily_note_folder: StringSetting
    templates_folder: StringSetting
    link_format: LinkFormatSetting
    home_note: StringSetting
    daily_heading: StringSetting


class VaultPreferencesUpdate(BaseModel):
    """A partial change. A field left out is not touched. `null` clears the
    value stored in the app, so the inherited value or the default applies
    again (allowed on a field a variable locks). A blank folder or home note
    clears it too. A folder or note path is vault-relative: no `..`, no
    leading slash and no hidden folder such as `.cerebrum`. `daily_heading`
    is a date format such as `YYYY-MM-DD`."""

    daily_note_folder: str | None = None
    templates_folder: str | None = None
    link_format: LinkFormat | None = None
    home_note: str | None = None
    daily_heading: str | None = None


def _view(prefs: VaultPreferences) -> VaultPreferencesView:
    return VaultPreferencesView(
        daily_note_folder=string_setting(prefs.daily_note_folder),
        templates_folder=string_setting(prefs.templates_folder),
        link_format=link_format_setting(prefs.link_format),
        home_note=string_setting(prefs.home_note),
        daily_heading=string_setting(prefs.daily_heading),
    )


def _may_look(
    auth_db: sqlite3.Connection, caller: Caller, runtime: VaultRuntime
) -> bool:
    """Whoever may use the vault, and an admin who only manages it."""
    if caller_role(auth_db, caller, runtime) is not None:
        return True
    return (
        not caller.notes_only
        and management_role(auth_db, caller.user_id, runtime) is not None
    )


def readable_vault(
    vault: str,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultRuntime:
    """The served vault in the path, for anyone who may use it. One that is
    not served, or that the caller may not use, is a 404: an account learns
    no names of vaults it can't use."""
    runtime: VaultRuntime | None = request.app.state.vaults.get(vault)
    if runtime is not None and (runtime.removed or runtime.reason is not None):
        runtime = None
    if runtime is None or not _may_look(auth_db, caller, runtime):
        raise Refusal(404, _VAULT_NOT_FOUND, "vault_not_found")
    return runtime


@router.get("/vaults/{vault}/preferences", response_model=VaultPreferencesView)
def get_vault_preferences(
    runtime: VaultRuntime = Depends(readable_vault),
) -> VaultPreferencesView:
    return _view(current_settings().for_name(runtime.config.name))


def _requested(body: VaultPreferencesUpdate) -> dict[str, str | None]:
    """The fields the request names, cleaned, with `None` for a clear.
    A path that breaks the folder rules is a 422 in the rules' own words."""
    requested: dict[str, str | None] = {}
    # In the model's order, so the activity entries come out the same way.
    for name, value in body.model_dump(exclude_unset=True).items():
        if value is not None and name == "daily_heading":
            value = _clean_heading(value)
        elif value is not None and name != "link_format":
            value = _clean_path(name, value)
        requested[name] = value or None
    return requested


def _clean_heading(value: str) -> str:
    try:
        return clean_daily_heading(value, "daily_heading")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _clean_path(name: str, value: str) -> str:
    if value.strip().startswith("/"):
        raise HTTPException(
            status_code=422,
            detail=f"{name} must be relative to the vault, not start with '/', "
            f"got {value!r}",
        )
    clean = clean_home_note if name == "home_note" else clean_vault_folder
    try:
        cleaned = clean(value, name)
        _refuse_too_long(name, cleaned)
    except UnicodeEncodeError as exc:
        # A lone surrogate, which JSON can carry and no file name can.
        raise HTTPException(
            status_code=422, detail=f"{name} has a character no file name can hold"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return cleaned


def _refuse_too_long(name: str, path: str) -> None:
    """A path the file system can't hold would be saved, and then fail every
    daily note or template made under it. Counted in bytes, as it does."""
    if len(path.encode()) > MAX_PATH_BYTES:
        raise ValueError(f"{name} can be at most {MAX_PATH_BYTES} bytes long")
    if any(len(part.encode()) > MAX_NAME_BYTES for part in path.split("/")):
        raise ValueError(
            f"each folder or file name in {name} can be at most {MAX_NAME_BYTES} bytes"
        )


def _store(
    auth_db: sqlite3.Connection,
    caller: Caller,
    runtime: VaultRuntime,
    changes: dict[str, tuple[object, object]],
) -> None:
    """Upsert the row and write one activity entry per changed field. The
    caller holds the lock and the transaction. Column names come from the
    request model, never from input."""
    names = list(changes)
    columns = "".join(f", {name}" for name in names)
    marks = ", ?" * len(names)
    updates = "".join(f", {name} = excluded.{name}" for name in names)
    auth_db.execute(
        f"INSERT INTO vault_preferences (vault_id, updated_at, updated_by{columns})"  # noqa: S608
        f" VALUES (?, ?, ?{marks})"
        " ON CONFLICT (vault_id) DO UPDATE SET"
        f" updated_at = excluded.updated_at, updated_by = excluded.updated_by{updates}",
        (
            require_vault_id(auth_db, rule_key(runtime.config)),
            datetime.now(UTC).isoformat(),
            int(caller.user_id),
            *(new for _, new in changes.values()),
        ),
    )
    record_changes(
        auth_db, caller, runtime.config.name, "vault.preferences_changed", changes
    )


def _response(
    snapshot: EffectiveSettings, runtime: VaultRuntime
) -> VaultPreferencesView:
    return _view(snapshot.for_name(runtime.config.name))


@router.put("/vaults/{vault}/preferences", response_model=VaultPreferencesView)
def put_vault_preferences(
    vault: str,
    body: VaultPreferencesUpdate,
    request: Request,
    caller: Caller = Depends(get_caller),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultPreferencesView:
    """Change a vault's preferences. Everything is checked before anything
    is written. The row, one activity entry per changed field (always,
    whatever the log's switch says) are committed in one locked block, and
    the new live snapshot is published after the commit under the same lock,
    so two changes at once cannot publish a stale snapshot and the snapshot
    is never ahead of the database."""
    runtime = managed_vault(
        request, auth_db, caller, vault, "maintainer", MAINTAINER_REQUIRED
    )
    requested = _requested(body)
    refuse_locked(current_settings().for_name(runtime.config.name), requested)
    with auth_write_lock:
        with auth_db:
            vault_id = require_vault_id(auth_db, rule_key(runtime.config))
            stored = read_stored_settings(auth_db).vaults.get(vault_id, StoredVault())
            changes = stored_changes(stored, requested)
            if changes:
                _store(auth_db, caller, runtime, changes)
            snapshot = resolve_effective_settings(request.app, auth_db)
        # Committed: now the live snapshot may follow, before the lock goes.
        apply_effective_settings(request.app, snapshot)
    return _response(snapshot, runtime)
