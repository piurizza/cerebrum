"""How one effective setting is shown by the REST API: its value, where the
value came from and whether the app may change it. Instance settings and a
vault's preferences share these, so Settings can draw both the same way."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from cerebrum.settings_store import EffectiveField

FieldSource = Literal["env", "stored", "inherited", "default"]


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


class BoolSetting(SettingFieldBase):
    value: bool
    # The value saved in the app under a lock, which applies if the variable
    # is removed; None when nothing is saved or nothing locks the field.
    shadowed: bool | None


class IntSetting(SettingFieldBase):
    value: int
    shadowed: int | None


class StringSetting(SettingFieldBase):
    value: str
    shadowed: str | None


def bool_setting(field: EffectiveField[bool]) -> BoolSetting:
    return BoolSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        shadowed=field.shadowed,
    )


def int_setting(field: EffectiveField[int]) -> IntSetting:
    return IntSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        shadowed=field.shadowed,
    )


def string_setting(field: EffectiveField[str]) -> StringSetting:
    return StringSetting(
        value=field.value,
        source=field.source,
        env_var=field.env_var,
        locked=field.locked,
        shadowed=field.shadowed,
    )
