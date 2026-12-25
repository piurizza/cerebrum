from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from cerebrum.accounts.vault_access import default_level, main_access_lock, rule_key
from cerebrum.accounts.vault_policy import get_vault_policy
from cerebrum.api.deps import get_auth_db, get_caller, require_admin, require_person
from cerebrum.api.setting_fields import (
    BoolSetting,
    IntSetting,
    StringSetting,
    bool_setting,
    int_setting,
    record_changes,
    refuse_locked,
    stored_changes,
    string_setting,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import DefaultAccessRole, get_settings
from cerebrum.settings_store import (
    MAX_RETENTION_DAYS,
    MAX_TOKEN_DAYS,
    EffectiveSettings,
    InstancePreferences,
    apply_effective_settings,
    current_settings,
    is_known_timezone,
    read_stored_settings,
    resolve_effective_settings,
    server_timezone,
)

router = APIRouter()


class InstanceFields(BaseModel):
    """The settings an admin can change here, each with where it came from.
    Retention 0 is "keep forever" and the timezone `server` is the server's
    own zone, as in a PUT."""

    # The longest a new API token may last, in days; 0 is no limit.
    token_max_days: IntSetting
    activity_log: BoolSetting
    activity_retention_days: IntSetting
    timezone: StringSetting


class InstanceSettings(BaseModel):
    """The instance-wide switches. `fields` holds the ones editable in the
    app; the flat values beside it are what applies now, kept for existing
    readers."""

    # What an account without a rule on the main vault may do there now:
    # `CEREBRUM_MAIN_VAULT_ACCESS` when it is set, else the default an owner
    # stored in the app, else `write`. Read-only here: the vault's Access
    # panel changes it (and shows when the variable locks it).
    main_vault_access: DefaultAccessRole
    # The variable that sets it on the server (`CEREBRUM_MAIN_VAULT_ACCESS`)
    # when that is non-blank: then it cannot be changed in the app. `None`
    # otherwise.
    main_vault_access_env_var: str | None
    # What the main vault's default becomes when the one saved in the app is
    # cleared: the variable's value when it is set, else the built-in
    # default. Never the saved value.
    main_vault_access_fallback: DefaultAccessRole
    # Whether changes and admin actions are recorded, and how many days
    # an entry is kept (`None`: forever). Same values as in `fields`.
    activity_log: bool
    activity_retention_days: int | None
    fields: InstanceFields
    # The server process's own zone as an IANA name (`UTC` when it cannot
    # tell), which the timezone `server` stands for.
    server_timezone: str
    # `CEREBRUM_VAULTS_DIR` ("" when blank) and whether, in a container, it
    # is on the container's own filesystem, so vaults made there would be
    # lost with the container (`vault_registry.py`).
    vaults_dir: str
    vaults_dir_not_mounted: bool
    # False where admins need a rule, or emergency access, to read a vault
    # (`CEREBRUM_ADMINS_USE_EVERY_VAULT`). Not changed here: whoever runs the
    # server decides it, not an admin it is about.
    admins_use_every_vault: bool


class InstanceSettingsUpdate(BaseModel):
    """A partial change. A field left out is not touched; `null` clears the
    value stored in the app, so the default applies (allowed on a field a
    variable locks)."""

    # Tokens made before keep the end date they have, or none.
    token_max_days: int | None = Field(
        default=None, ge=0, le=MAX_TOKEN_DAYS, strict=True
    )
    activity_log: StrictBool | None = None
    # Days an entry is kept, up to 100 years; 0 keeps everything.
    activity_retention_days: int | None = Field(
        default=None, ge=0, le=MAX_RETENTION_DAYS, strict=True
    )
    # An IANA zone name, or `server` for the server's own zone.
    timezone: str | None = None


def _fields(prefs: InstancePreferences) -> InstanceFields:
    return InstanceFields(
        token_max_days=int_setting(prefs.token_max_days),
        activity_log=bool_setting(prefs.activity_log),
        activity_retention_days=int_setting(prefs.activity_retention_days),
        timezone=string_setting(prefs.timezone),
    )


def _main_vault_access(
    auth_db: sqlite3.Connection,
) -> tuple[DefaultAccessRole, DefaultAccessRole]:
    """The main vault's default access in force (KTD6), and what it falls
    back to with the one saved in the app cleared."""
    main = get_settings().vault_configs()[0]
    stored = get_vault_policy(auth_db, rule_key(main)).access_without_rule
    return (
        cast(DefaultAccessRole, default_level(main, stored)),
        cast(DefaultAccessRole, default_level(main, None)),
    )


def _response(
    request: Request, snapshot: EffectiveSettings, auth_db: sqlite3.Connection
) -> InstanceSettings:
    settings = get_settings()
    access, access_fallback = _main_vault_access(auth_db)
    return InstanceSettings(
        main_vault_access=access,
        main_vault_access_env_var=main_access_lock(),
        main_vault_access_fallback=access_fallback,
        activity_log=snapshot.instance.activity_log.value,
        activity_retention_days=snapshot.activity_retention_days,
        fields=_fields(snapshot.instance),
        server_timezone=server_timezone(),
        admins_use_every_vault=settings.cerebrum_admins_use_every_vault,
        vaults_dir=str(settings.cerebrum_vaults_dir or ""),
        vaults_dir_not_mounted=bool(
            getattr(request.app.state, "vaults_dir_not_mounted", False)
        ),
    )


@router.get("/instance-settings", response_model=InstanceSettings)
def get_instance_settings(
    request: Request,
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> InstanceSettings:
    return _response(request, current_settings(), auth_db)


def _requested(body: InstanceSettingsUpdate) -> dict[str, object]:
    """The fields the request names, with `null` for a clear."""
    return body.model_dump(exclude_unset=True)


def _check(snapshot: EffectiveSettings, requested: dict[str, object]) -> None:
    """422 for a time zone this server does not know, 409 for a value on a
    field a variable sets."""
    zone = requested.get("timezone")
    if isinstance(zone, str) and not is_known_timezone(zone):
        raise HTTPException(
            status_code=422,
            detail=f"{zone!r} is not a time zone this server knows: use a name "
            "such as Europe/Rome, or 'server' for the server's own zone",
        )
    refuse_locked(snapshot.instance, requested)


def _stored_value(value: object) -> object:
    """A value as the `instance_settings` column holds it."""
    return int(value) if isinstance(value, bool) else value


@router.put(
    "/instance-settings",
    response_model=InstanceSettings,
    dependencies=[Depends(require_person)],
)
def put_instance_settings(
    body: InstanceSettingsUpdate,
    request: Request,
    caller: Caller = Depends(get_caller),
    _identity: str = Depends(require_admin),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> InstanceSettings:
    """Change instance settings. The row, one activity entry per changed
    field (always, whatever the log's switch says) are committed in one
    locked block, and the new live snapshot is published after the commit
    under the same lock, so two changes at once cannot leave a stale
    snapshot and the snapshot is never ahead of the database."""
    requested = _requested(body)
    _check(current_settings(), requested)
    with auth_write_lock:
        with auth_db:
            changes = stored_changes(read_stored_settings(auth_db).instance, requested)
            if changes:
                # Column names come from the request model, never from input.
                assignments = "".join(f", {name} = ?" for name in changes)
                sql = (
                    "UPDATE instance_settings SET updated_at = ?, updated_by = ?"
                    f"{assignments} WHERE id = 1"
                )
                auth_db.execute(
                    sql,
                    (
                        datetime.now(UTC).isoformat(),
                        int(caller.user_id),
                        *(_stored_value(new) for _, new in changes.values()),
                    ),
                )
                record_changes(auth_db, caller, None, "settings.changed", changes)
            snapshot = resolve_effective_settings(request.app, auth_db)
        # Committed: now the live snapshot may follow, before the lock goes.
        apply_effective_settings(request.app, snapshot)
    return _response(request, snapshot, auth_db)
