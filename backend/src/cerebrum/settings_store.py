"""The effective settings the server runs on: what an admin changed in the app
(`instance_settings`, `vault_preferences` in the accounts database) laid over
what the environment and the built-in defaults say.

Per field, the first of these that applies wins:

1. a non-blank environment variable (`source` is `env`: the field is locked,
   and `env_var` names the variable that set it);
2. the value stored in the app (`stored`);
3. for a vault other than the main vault, the main vault's environment value
   (`inherited`), never its stored one, so whoever maintains the main vault
   cannot change another vault's behaviour. A vault's home note is never
   inherited: a note path only means something inside its own vault;
4. the built-in default.

A stored value under a lock is kept in `shadowed`, so Settings can say what
applies if the variable is removed. `fallback` and `fallback_source` say what
the field would resolve to with its stored value cleared (steps 1, 3 and 4),
so Settings can say what a Reset goes back to.

`EffectiveSettings` is immutable and built from memory-only inputs once the
two tables are read, so reading it never touches the database: a request, the
activity writer and an MCP tool all read it through `current_settings()`.
`rebuild_effective_settings` re-reads the tables, swaps in a new snapshot and
updates every live vault's config, and runs at startup, after every change to
these tables, and when a vault is created, restored or removed. A change
resolves the new snapshot inside its transaction (`resolve_effective_settings`:
a failure rolls the write back) and applies it only after the commit
(`apply_effective_settings`), under the same lock.

One uvicorn worker serves the app (`backend/Dockerfile`), so rebuilding in
this process is enough for every reader to see a change at once. A second
worker would keep serving its old snapshot until it restarted; running more
than one would need a change notification first.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast
from zoneinfo import ZoneInfo, available_timezones

from fastapi import FastAPI

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_identity import vault_id_for_key
from cerebrum.preference_rules import (
    clean_daily_heading,
    clean_home_note,
    clean_vault_folder,
)
from cerebrum.settings import (
    DEFAULT_DAILY_NOTE_FOLDER,
    DEFAULT_LINK_FORMAT,
    DEFAULT_TEMPLATES_FOLDER,
    ExtraVault,
    LinkFormat,
    Settings,
    VaultConfig,
    get_settings,
)

if TYPE_CHECKING:
    from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

FieldSource = Literal["env", "stored", "inherited", "default"]
# Where a field lands when its stored value is cleared.
FallbackSource = Literal["env", "inherited", "default"]

# What the stored timezone says for "the server's own zone" (an IANA name
# says any other), and what the stored retention says for "keep forever".
SERVER_TIMEZONE = "server"
KEEP_FOREVER = 0
# The most days of retention the app accepts: 100 years. Beyond it a date
# calculation overflows.
MAX_RETENTION_DAYS = 36500
# The same for the days a new API token lasts.
MAX_TOKEN_DAYS = 36500

# The variable that sets a vault's own preferences in `CEREBRUM_VAULTS`.
_VAULTS_VARIABLE = "CEREBRUM_VAULTS"


@dataclass(frozen=True)
class EffectiveField[T]:
    """One setting's value and where it came from. `env_var` names the
    variable behind an `env` value (`CEREBRUM_VAULTS` for a vault's own
    entry) and behind an `inherited` one (the main vault's variable).
    `shadowed` is the value stored in the app while a variable locks the
    field, `None` otherwise. `fallback` is the value the field would have
    with nothing stored, and `fallback_source` where that comes from."""

    value: T
    source: FieldSource
    fallback: T
    fallback_source: FallbackSource
    env_var: str | None = None
    shadowed: T | None = None

    @property
    def locked(self) -> bool:
        """Whether an environment variable sets this field, so the app
        cannot give it a new value."""
        return self.source == "env"


@dataclass(frozen=True)
class InstancePreferences:
    """The instance-wide settings. `activity_retention_days` is days, with
    0 for "keep forever"; `timezone` is an IANA name or `server`;
    `token_max_days` is the longest a new API token may last, 0 for any."""

    token_max_days: EffectiveField[int]
    activity_log: EffectiveField[bool]
    activity_retention_days: EffectiveField[int]
    timezone: EffectiveField[str]


@dataclass(frozen=True)
class VaultPreferences:
    """One vault's note preferences."""

    daily_note_folder: EffectiveField[str]
    templates_folder: EffectiveField[str]
    link_format: EffectiveField[LinkFormat]
    home_note: EffectiveField[str]
    daily_heading: EffectiveField[str]


@dataclass(frozen=True)
class StoredInstance:
    """The `instance_settings` row: `None` is "not set in the app"."""

    token_max_days: int | None = None
    activity_log: bool | None = None
    activity_retention_days: int | None = None
    timezone: str | None = None


@dataclass(frozen=True)
class StoredVault:
    """One `vault_preferences` row: `None` is "not set in the app"."""

    daily_note_folder: str | None = None
    templates_folder: str | None = None
    link_format: str | None = None
    home_note: str | None = None
    daily_heading: str | None = None


@dataclass(frozen=True)
class StoredSettings:
    """Everything the two tables hold, vaults by their `vaults.id`."""

    instance: StoredInstance = StoredInstance()
    vaults: Mapping[int, StoredVault] = MappingProxyType({})


@dataclass(frozen=True, eq=False)
class EffectiveSettings:
    """A snapshot of every setting's effective value, built by
    `build_effective_settings` and never changed afterwards."""

    instance: InstancePreferences
    # The live vaults' preferences by `vaults.id`.
    vaults: Mapping[int, VaultPreferences]
    # The id each live vault's name meant when the snapshot was built.
    vault_ids: Mapping[str, int]
    # What the snapshot was resolved against, for a vault it has no row for.
    settings: Settings
    # The zone `vault_date` uses; `None` is the server's own zone.
    zone: ZoneInfo | None

    def for_vault(self, vault_id: int, name: str) -> VaultPreferences:
        """The preferences of vault `vault_id`, called `name`. An id the
        snapshot does not hold (a vault created since it was built) still
        resolves, through the same chain with nothing stored."""
        found = self.vaults.get(vault_id)
        if found is not None:
            return found
        return resolve_vault(self.settings, name, StoredVault())

    def for_name(self, name: str) -> VaultPreferences:
        """The preferences of the live vault called `name`, or the chain's
        answer with nothing stored for a name the snapshot does not know."""
        vault_id = self.vault_ids.get(name)
        if vault_id is None:
            return resolve_vault(self.settings, name, StoredVault())
        return self.for_vault(vault_id, name)

    @property
    def activity_retention_days(self) -> int | None:
        """Days an activity entry is kept, `None` for forever."""
        days = self.instance.activity_retention_days.value
        return None if days == KEEP_FOREVER else days

    def vault_date(self, moment: datetime) -> date:
        """The day `moment` falls on in the effective time zone."""
        # `astimezone(None)` converts to the server's local zone.
        return moment.astimezone(self.zone).date()


# Resolving one field.


def _pick[T](
    *,
    env: tuple[T, str] | None,
    stored: T | None,
    inherited: tuple[T, str] | None,
    default: T,
) -> EffectiveField[T]:
    """The first of environment, stored value, inherited value and default
    that is there."""
    if env is not None:
        value, env_var = env
        return EffectiveField(value, "env", value, "env", env_var, shadowed=stored)
    fallback: T
    fallback_source: FallbackSource
    variable: str | None
    if inherited is not None:
        (fallback, variable), fallback_source = inherited, "inherited"
    else:
        fallback, variable, fallback_source = default, None, "default"
    if stored is not None:
        return EffectiveField(stored, "stored", fallback, fallback_source)
    # Nothing stored: the value is its own fallback.
    return EffectiveField(
        fallback, fallback_source, fallback, fallback_source, variable
    )


def _env[T](settings: Settings, field_name: str) -> tuple[T, str] | None:
    """The value and variable of a main-vault or instance field the
    environment sets."""
    variable = settings.env_var_for(field_name)
    if variable is None:
        return None
    return cast(T, getattr(settings, field_name)), variable


@lru_cache(maxsize=1)
def _known_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def is_known_timezone(name: str) -> bool:
    """Whether `name` is `server` or an IANA zone this machine knows."""
    return name == SERVER_TIMEZONE or name in _known_zones()


def server_timezone(localtime: str = "/etc/localtime") -> str:
    """The server process's own zone as an IANA name, for Settings to show
    next to "the server's zone". A valid `TZ` names it; otherwise the target
    of the `localtime` link under a `zoneinfo` folder does. When neither
    says (no link, a POSIX `TZ` such as `CET-1`), the zone's current offset:
    `UTC`, or `UTC+02:00`. Never raises."""
    try:
        override = os.environ.get("TZ", "").strip().removeprefix(":")
        if override in _known_zones():
            return override
        if not override:
            _, found, name = os.path.realpath(localtime).rpartition("zoneinfo/")
            if found and name in _known_zones():
                return name
        offset = datetime.now().astimezone().utcoffset()
        minutes = round(offset.total_seconds() / 60) if offset else 0
    except (OSError, ValueError, OverflowError):
        return "UTC"
    if minutes == 0:
        return "UTC"
    sign = "+" if minutes > 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _usable_zone(name: str | None) -> str | None:
    """A stored time zone as it can be used: `server` or a name this
    machine's tzdata knows. Anything else is dropped with a warning, so a
    zone a later image no longer has falls back to the default."""
    if name is None or name == SERVER_TIMEZONE:
        return name
    if name in _known_zones():
        return name
    logger.warning(
        "the stored time zone %r is not known to this server's tzdata; "
        "using the default (the server's zone) until it is changed in Settings",
        name,
    )
    return None


def _usable_retention(days: int | None) -> int | None:
    """A stored retention as it can be used: 0 (forever) to
    `MAX_RETENTION_DAYS`. A value outside that (a hand-edited database) is
    dropped with a warning."""
    if days is None or 0 <= days <= MAX_RETENTION_DAYS:
        return days
    logger.warning(
        "the stored activity retention of %d days is outside 0 to %d; "
        "using the default until it is changed in Settings",
        days,
        MAX_RETENTION_DAYS,
    )
    return None


def _usable_folder(value: str | None, field_name: str) -> str | None:
    """A stored folder as it can be used, `None` when nothing is there or
    it breaks the folder rules (a hand-edited database): that is logged,
    not fatal."""
    if value is None:
        return None
    try:
        return clean_vault_folder(value, f"the stored {field_name}") or None
    except ValueError as exc:
        logger.warning("ignoring a stored vault preference: %s", exc)
        return None


def _usable_daily_heading(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return clean_daily_heading(value, "the stored daily_heading") or None
    except ValueError as exc:
        logger.warning("ignoring a stored vault preference: %s", exc)
        return None


def _usable_home_note(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return clean_home_note(value, "the stored home_note") or None
    except ValueError as exc:
        logger.warning("ignoring a stored vault preference: %s", exc)
        return None


def resolve_instance(settings: Settings, stored: StoredInstance) -> InstancePreferences:
    """The instance-wide settings: environment, then stored, then default."""
    return InstancePreferences(
        token_max_days=_pick(
            env=_env(settings, "cerebrum_token_max_days"),
            stored=stored.token_max_days,
            inherited=None,
            default=0,
        ),
        activity_log=_pick(
            env=_env(settings, "cerebrum_activity_log"),
            stored=stored.activity_log,
            inherited=None,
            default=False,
        ),
        activity_retention_days=_pick(
            env=_env(settings, "cerebrum_activity_retention_days"),
            stored=_usable_retention(stored.activity_retention_days),
            inherited=None,
            default=KEEP_FOREVER,
        ),
        timezone=_pick(
            env=_env(settings, "cerebrum_timezone"),
            stored=_usable_zone(stored.timezone),
            inherited=None,
            default=SERVER_TIMEZONE,
        ),
    )


def _own_entry(settings: Settings, name: str) -> ExtraVault | None:
    """The `CEREBRUM_VAULTS` entry called `name`, `None` for the main vault
    and for a vault created in the app."""
    for extra in settings.cerebrum_vaults:
        if extra.name == name:
            return extra
    return None


def resolve_vault(
    settings: Settings, name: str, stored: StoredVault
) -> VaultPreferences:
    """The preferences of the vault called `name` (the main vault when it
    is `CEREBRUM_VAULT_NAME`), given what is stored for it. The chain is in
    the module docstring."""
    is_main = name == settings.cerebrum_vault_name
    entry = None if is_main else _own_entry(settings, name)

    def env[T](field_name: str) -> tuple[T, str] | None:
        """What the environment says for this vault itself: the main
        vault's variable, or the vault's own `CEREBRUM_VAULTS` entry."""
        if is_main:
            return _env(settings, f"cerebrum_{field_name}")
        value = None if entry is None else getattr(entry, field_name)
        return None if value is None else (cast(T, value), _VAULTS_VARIABLE)

    def inherited[T](field_name: str) -> tuple[T, str] | None:
        """The main vault's variable, for a vault that is not the main one."""
        return None if is_main else _env(settings, f"cerebrum_{field_name}")

    return VaultPreferences(
        daily_note_folder=_pick(
            env=env("daily_note_folder"),
            stored=_usable_folder(stored.daily_note_folder, "daily_note_folder"),
            inherited=inherited("daily_note_folder"),
            default=DEFAULT_DAILY_NOTE_FOLDER,
        ),
        templates_folder=_pick(
            env=env("templates_folder"),
            stored=_usable_folder(stored.templates_folder, "templates_folder"),
            inherited=inherited("templates_folder"),
            default=DEFAULT_TEMPLATES_FOLDER,
        ),
        link_format=_pick(
            env=env("link_format"),
            stored=_usable_link_format(stored.link_format),
            inherited=inherited("link_format"),
            default=DEFAULT_LINK_FORMAT,
        ),
        # Never inherited.
        home_note=_pick(
            env=env("home_note"),
            stored=_usable_home_note(stored.home_note),
            inherited=None,
            default="",
        ),
        daily_heading=_pick(
            env=env("daily_heading"),
            stored=_usable_daily_heading(stored.daily_heading),
            inherited=inherited("daily_heading"),
            default="",
        ),
    )


def _usable_link_format(value: str | None) -> LinkFormat | None:
    if value in ("markdown", "wikilink"):
        return cast(LinkFormat, value)
    return None


# Building and reading the snapshot.


def build_effective_settings(
    settings: Settings,
    stored: StoredSettings | None = None,
    vault_ids: Mapping[str, int] | None = None,
) -> EffectiveSettings:
    """Resolve every field. `vault_ids` maps each live vault's name to its
    `vaults.id`; a vault without a stored row resolves with nothing stored.
    Reads no database."""
    stored = stored or StoredSettings()
    ids = dict(vault_ids or {})
    instance = resolve_instance(settings, stored.instance)
    zone_name = instance.timezone.value
    return EffectiveSettings(
        instance=instance,
        vaults=MappingProxyType(
            {
                vault_id: resolve_vault(
                    settings, name, stored.vaults.get(vault_id, StoredVault())
                )
                for name, vault_id in ids.items()
            }
        ),
        vault_ids=MappingProxyType(ids),
        settings=settings,
        zone=None if zone_name == SERVER_TIMEZONE else ZoneInfo(zone_name),
    )


def read_stored_settings(auth_db: sqlite3.Connection) -> StoredSettings:
    """Both tables. The caller holds `auth_write_lock`."""
    row = auth_db.execute(
        "SELECT token_max_days, activity_log, activity_retention_days, timezone"
        " FROM instance_settings WHERE id = 1"
    ).fetchone()
    instance = StoredInstance()
    if row is not None:
        instance = StoredInstance(
            token_max_days=row["token_max_days"],
            activity_log=None
            if row["activity_log"] is None
            else bool(row["activity_log"]),
            activity_retention_days=row["activity_retention_days"],
            timezone=row["timezone"],
        )
    vaults = {
        prefs["vault_id"]: StoredVault(
            daily_note_folder=prefs["daily_note_folder"],
            templates_folder=prefs["templates_folder"],
            link_format=prefs["link_format"],
            home_note=prefs["home_note"],
            daily_heading=prefs["daily_heading"],
        )
        for prefs in auth_db.execute(
            "SELECT vault_id, daily_note_folder, templates_folder, link_format,"
            " home_note, daily_heading FROM vault_preferences"
        )
    }
    return StoredSettings(instance=instance, vaults=MappingProxyType(vaults))


# The module-level holder. `record_activity` and the MCP tools have no app or
# request to read `app.state` from, so the live snapshot is also kept here;
# `app.state.effective_settings` is the same object. Single-worker only: the
# snapshot lives in this process, so a second uvicorn worker would not see a
# change until it restarted (see the module docstring).
class _Holder:
    snapshot: EffectiveSettings | None = None


_LIVE = _Holder()


def current_settings() -> EffectiveSettings:
    """The live snapshot. Memory only, safe on any hot path.

    Outside a running app (nothing published) it is resolved from the
    environment alone, with nothing stored, which is what the server itself
    starts from."""
    published = _LIVE.snapshot
    if published is not None:
        return published
    return build_effective_settings(get_settings())


def publish_settings(app: FastAPI, snapshot: EffectiveSettings) -> None:
    """Make `snapshot` the live one, on the module holder and on `app.state`."""
    _LIVE.snapshot = snapshot
    app.state.effective_settings = snapshot


def clear_settings(app: FastAPI) -> None:
    """Forget the live snapshot, at shutdown."""
    _LIVE.snapshot = None
    app.state.effective_settings = None


def apply_to_config(config: VaultConfig, prefs: VaultPreferences) -> VaultConfig:
    """`config` with the effective folders, link format and home note."""
    return dataclasses.replace(
        config,
        daily_note_folder=prefs.daily_note_folder.value,
        templates_folder=prefs.templates_folder.value,
        link_format=prefs.link_format.value,
        home_note=prefs.home_note.value,
        daily_heading=prefs.daily_heading.value,
    )


def resolve_effective_settings(
    app: FastAPI,
    auth_db: sqlite3.Connection,
    include: Iterable[VaultRuntime] = (),
) -> EffectiveSettings:
    """Read both tables and resolve a new snapshot, changing nothing live.
    `include` is runtimes about to join `app.state.vaults` (a vault being
    created or restored). Called inside the transaction that wrote what the
    snapshot should show, it sees those writes: a failure here rolls the
    writes back and leaves the live snapshot as it was. Pair it with
    `apply_effective_settings` once the transaction has committed.

    The caller holds `auth_write_lock`."""
    runtimes = {runtime.config.name: runtime for runtime in app.state.vaults.values()}
    runtimes.update({runtime.config.name: runtime for runtime in include})
    vault_ids: dict[str, int] = {}
    for name, runtime in runtimes.items():
        vault_id = vault_id_for_key(auth_db, rule_key(runtime.config))
        if vault_id is not None:
            vault_ids[name] = vault_id
    return build_effective_settings(
        get_settings(), read_stored_settings(auth_db), vault_ids
    )


def apply_effective_settings(
    app: FastAPI,
    snapshot: EffectiveSettings,
    include: Iterable[VaultRuntime] = (),
) -> None:
    """Publish `snapshot` and give every live vault's runtime (and each of
    `include`) a config that follows it. Memory only, so it cannot fail on
    the database; run it after the transaction that wrote the settings has
    committed, still holding `auth_write_lock`, so the snapshot never gets
    ahead of the database and two changes at once cannot publish a stale
    one."""
    runtimes = {runtime.config.name: runtime for runtime in app.state.vaults.values()}
    runtimes.update({runtime.config.name: runtime for runtime in include})
    for name, runtime in runtimes.items():
        runtime.config = apply_to_config(runtime.config, snapshot.for_name(name))
    publish_settings(app, snapshot)


def rebuild_effective_settings(
    app: FastAPI,
    auth_db: sqlite3.Connection,
    include: Iterable[VaultRuntime] = (),
) -> EffectiveSettings:
    """Resolve and apply a new snapshot in one step, for a caller that has
    nothing of its own left to write (startup, a removed vault). A caller
    that writes the tables first resolves inside its transaction and applies
    after the commit instead (see `resolve_effective_settings`).

    The caller holds `auth_write_lock`; this function never takes it (it is
    not reentrant)."""
    snapshot = resolve_effective_settings(app, auth_db, include)
    apply_effective_settings(app, snapshot, include)
    return snapshot
