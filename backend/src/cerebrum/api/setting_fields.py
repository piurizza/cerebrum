"""How one effective setting is shown by the REST API: its value, where the
value came from and whether the app may change it. Instance settings and a
vault's preferences share these, so Settings can draw both the same way."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

from cerebrum.activity import add_activity_entry, rest_channel
from cerebrum.auth import Caller
from cerebrum.settings import LinkFormat
from cerebrum.settings_store import EffectiveField

FieldSource = Literal["env", "stored", "inherited", "default"]
FallbackSource = Literal["env", "inherited", "default"]


class SettingFieldBase(BaseModel):
    """What every field reports besides its value."""

    # `env`: an environment variable sets it (locked). `stored`: saved in
    # the app. `inherited`: the main vault's server setting, for another
    # vault. `default`: the built-in default.
    source: FieldSource
    # The variable behind `env`, or behind `inherited` (the main vault's).
    env_var: str | None
    # True when a variable sets it: a new value is refused with 409, and
    # `null` clears only the stored value.
    locked: bool
    # Where the field lands when its saved value is cleared (a Reset): `env`
    # (a variable locks it, so it is its value), `inherited` (the main
    # vault's server setting) or `default`. `fallback_value` is that value.
    fallback_source: FallbackSource


class BoolSetting(SettingFieldBase):
    value: bool
    fallback_value: bool
    # The value saved in the app under a lock, which applies if the variable
    # is removed; None when nothing is saved or nothing locks the field.
    shadowed: bool | None


class IntSetting(SettingFieldBase):
    value: int
    fallback_value: int
    shadowed: int | None


class StringSetting(SettingFieldBase):
    value: str
    fallback_value: str
    shadowed: str | None


class LinkFormatSetting(SettingFieldBase):
    value: LinkFormat
    fallback_value: LinkFormat
    shadowed: LinkFormat | None


def bool_setting(field: EffectiveField[bool]) -> BoolSetting:
    return BoolSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        fallback_value=field.fallback,
        fallback_source=field.fallback_source,
        shadowed=field.shadowed,
    )


def int_setting(field: EffectiveField[int]) -> IntSetting:
    return IntSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        fallback_value=field.fallback,
        fallback_source=field.fallback_source,
        shadowed=field.shadowed,
    )


def string_setting(field: EffectiveField[str]) -> StringSetting:
    return StringSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        fallback_value=field.fallback,
        fallback_source=field.fallback_source,
        shadowed=field.shadowed,
    )


def link_format_setting(field: EffectiveField[LinkFormat]) -> LinkFormatSetting:
    return LinkFormatSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        fallback_value=field.fallback,
        fallback_source=field.fallback_source,
        shadowed=field.shadowed,
    )


def locked_message(name: str, env_var: str | None) -> str:
    """The 409 text for a new value on a field a variable sets. A vault's own
    `CEREBRUM_VAULTS` entry is a key to remove, not a variable."""
    if env_var == "CEREBRUM_VAULTS":
        return (
            f"{name} is set on the server by CEREBRUM_VAULTS: remove its key "
            "from this vault's entry to change it here"
        )
    return (
        f"{name} is set on the server by {env_var}: "
        "remove that variable to change it here"
    )


def refuse_locked(fields: object, requested: Mapping[str, object]) -> None:
    """409 for a value on a field a variable sets, naming the variable. `fields`
    holds an `EffectiveField` per name in `requested`; `None` (a clear) is
    always allowed."""
    for name, value in requested.items():
        field: EffectiveField[object] = getattr(fields, name)
        if value is not None and field.locked:
            raise HTTPException(
                status_code=409, detail=locked_message(name, field.env_var)
            )


def stored_changes(
    old: object, requested: Mapping[str, object]
) -> dict[str, tuple[object, object]]:
    """Per field the request changes in what is stored (`old` holds the
    stored values by name): `(old, new)`."""
    return {
        name: (getattr(old, name), new)
        for name, new in requested.items()
        if getattr(old, name) != new
    }


def record_changes(
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: str | None,
    action: str,
    changes: Mapping[str, tuple[object, object]],
) -> None:
    """One activity entry per changed field, `{field, old, new}`, written
    whatever the log's switch says. The caller holds the lock and the
    transaction."""
    for name, (old, new) in changes.items():
        add_activity_entry(
            auth_db,
            caller,
            rest_channel(caller),
            vault,
            action,
            detail={"field": name, "old": old, "new": new},
        )
