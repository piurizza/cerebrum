from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# JWTs and setup tokens are only as strong as the secret they're signed/
# compared against; 32 bytes (256 bits) matches the minimum HMAC-SHA256
# needs to be collision/brute-force resistant. Enforced below rather than
# left to deployers, since a short or missing secret fails silently at
# request time (any string "works") instead of loudly at startup.
_MIN_AUTH_SECRET_BYTES = 32

# Defaults for the vault folder settings below, also what a blank value
# falls back to.
DEFAULT_DAILY_NOTE_FOLDER = "daily"
DEFAULT_TEMPLATES_FOLDER = "templates"

# A vault's name goes into addresses (`/v/<name>/`) and MCP arguments, so
# it is kept to characters that need no escaping in either.
_VAULT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_VAULT_NAME_RULE = (
    "lowercase letters, digits, '-' and '_', starting with a letter or digit, "
    "at most 64 characters"
)
_DEFAULT_VAULT_NAME = "default"

LinkFormat = Literal["markdown", "wikilink"]
DEFAULT_LINK_FORMAT: LinkFormat = "markdown"
# What an account may do in a vault: the role of an access rule, and the
# main vault's default for accounts without one. `none` means nothing.
AccessLevel = Literal["write", "read", "none"]

# The whole ladder of what an account may do in a vault, lowest first: each
# rung includes the ones below it (R5). The accounts database stores any of
# them as a rule; `AccessLevel` above is the part of it the admin API and
# `CEREBRUM_MAIN_VAULT_ACCESS` give out so far.
AccessRole = Literal["none", "read", "propose", "write", "maintainer", "owner"]
ROLE_LADDER: tuple[AccessRole, ...] = (
    "none",
    "read",
    "propose",
    "write",
    "maintainer",
    "owner",
)
# The highest rung an agent account is ever given (R28).
AGENT_ROLE_CAP: AccessRole = "write"
# What a vault gives accounts without a rule: the ladder up to
# `DEFAULT_ACCESS_CAP`, never maintainer or owner (R5). The one definition:
# the policy checks, the request model and `vault_role` derive from it.
# `auth_schema.sql`'s CHECK on `vault_settings.access_without_rule` repeats
# it in SQL, and a test keeps the two equal.
DefaultAccessRole = Literal["none", "read", "propose", "write"]
DEFAULT_ACCESS_CAP: AccessRole = "write"
# What a group of the identity provider can be given on a vault.
GroupAccessRole = Literal["read", "propose", "write"]

# Defaults for the OpenID Connect settings below, also what a blank value
# falls back to.
_OIDC_DEFAULTS = {
    "oidc_provider_name": "SSO",
    "oidc_scopes": "openid profile email",
    "oidc_groups_claim": "groups",
}
# What the embeddings settings fall back to: the model Cerebrum's own
# embedder serves, with the prefixes its training needs.
_EMBEDDINGS_DEFAULTS = {
    "model": "intfloat/multilingual-e5-small",
    "query_prefix": "query: ",
    "passage_prefix": "passage: ",
}

# Hosts an `http://` issuer may use without `oidc_allow_insecure_issuer`:
# a provider on the same machine, where nothing crosses a network.
_LOOPBACK_ISSUER_HOSTS = ("localhost", "127.0.0.1")

# The settings an admin can also change in the app. Each is "set on the
# server" only when its variable is non-blank (`Settings.env_var_for`), so a
# blank one -- what a compose `${VAR:-}` passthrough gives -- leaves the
# field editable and the built-in default in force.
_APP_EDITABLE_FIELDS = (
    "cerebrum_daily_note_folder",
    "cerebrum_templates_folder",
    "cerebrum_link_format",
    "cerebrum_home_note",
    "cerebrum_activity_log",
    "cerebrum_activity_retention_days",
    "cerebrum_timezone",
    "cerebrum_token_max_days",
    "cerebrum_main_vault_access",
)
# The names the two folders had when they were baked into the frontend
# build; still read when the `CEREBRUM_*` variable is blank.
_LEGACY_FOLDER_FIELDS = {
    "cerebrum_daily_note_folder": "vite_daily_note_folder",
    "cerebrum_templates_folder": "vite_templates_folder",
}

logger = logging.getLogger(__name__)


def _is_set(raw: object) -> bool:
    """Whether a raw setting counts as given: anything but missing, `None`
    or a blank string."""
    if isinstance(raw, str):
        return bool(raw.strip())
    return raw is not None


def clean_vault_folder(
    value: str,
    setting: str,
    *,
    example: str = "a plain vault-relative folder like 'daily' or 'journal/daily'",
) -> str:
    """Trim whitespace and leading/trailing slashes; an empty result means
    "use the default". A leading slash would otherwise make every path
    built from the folder absolute. `.` and `..` segments fail startup
    loudly instead of producing paths that every note write then rejects."""
    folder = value.strip().strip("/")
    if not folder:
        return ""
    if any(ord(char) < 32 or ord(char) == 127 for char in folder):
        raise ValueError(f"{setting} can't contain control characters, got {value!r}")
    if any(segment in ("", ".", "..") for segment in folder.split("/")):
        raise ValueError(f"{setting} must be {example}, got {value!r}")
    # Same rule as `notes/wikilinks.py`'s `is_hidden_path`.
    if any(segment.startswith(".") for segment in folder.split("/")):
        raise ValueError(
            f"{setting} can't be inside a hidden folder, got "
            f"{value!r}: notes there are never indexed or listed"
        )
    return folder


def clean_home_note(value: str, setting: str) -> str:
    """A vault-relative note path for the start page, `.md` added when
    missing; empty means no start note. Same path rules as a folder."""
    note = clean_vault_folder(
        value,
        setting,
        example="a plain vault-relative note path like 'index.md' or 'notes/home.md'",
    )
    if note and not note.endswith(".md"):
        note += ".md"
    return note


def _default_index_path(vault: Path) -> Path:
    return vault / ".cerebrum" / "index.sqlite3"


class ExtraVault(BaseModel):
    """One entry of `CEREBRUM_VAULTS`. An omitted or blank optional key is
    kept as `None`, "not set here": it does not lock that setting for the
    vault, and `settings_store.py` resolves it (the app's stored value, then
    the main vault's server setting, then the default). `index_path` is the
    exception: blank means `<path>/.cerebrum/index.sqlite3`, the main
    vault's own rule."""

    # `forbid`: a misspelt key such as `readonly` must fail startup, not
    # quietly serve a vault writable.
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    path: Path
    read_only: bool = False
    index_path: Path | None = None
    daily_note_folder: str | None = None
    templates_folder: str | None = None
    link_format: LinkFormat | None = None
    # Not inherited: a note path only means something inside its own vault.
    home_note: str | None = None
    history: bool | None = None

    @staticmethod
    def _label(info: ValidationInfo) -> str:
        """`vault '<name>'` for error messages, once the name is valid."""
        name = info.data.get("name")
        return f"vault {name!r}" if name is not None else "vault"

    @field_validator("name")
    @classmethod
    def _require_valid_name(cls, value: str) -> str:
        if not _VAULT_NAME.match(value):
            raise ValueError(
                f"vault name {value!r} in CEREBRUM_VAULTS must be {_VAULT_NAME_RULE}"
            )
        return value

    @field_validator("path", mode="before")
    @classmethod
    def _require_path(cls, value: object, info: ValidationInfo) -> object:
        """A blank path would become `Path(".")`, the working folder."""
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"{cls._label(info)} in CEREBRUM_VAULTS needs a path")
        return value

    @field_validator("index_path", mode="before")
    @classmethod
    def _blank_index_path_means_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("daily_note_folder", "templates_folder")
    @classmethod
    def _normalize_vault_folder(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is None:
            return None
        setting = f"{cls._label(info)} {info.field_name}"
        return clean_vault_folder(value, setting) or None

    @field_validator("home_note")
    @classmethod
    def _normalize_home_note(
        cls, value: str | None, info: ValidationInfo
    ) -> str | None:
        if value is None:
            return None
        return clean_home_note(value, f"{cls._label(info)} home_note") or None

    @field_validator("link_format", mode="before")
    @classmethod
    def _normalize_link_format(cls, value: object) -> object:
        """Ignore case and surrounding spaces; blank means the main
        vault's format."""
        if isinstance(value, str):
            return value.strip().lower() or None
        return value


@dataclass(frozen=True)
class VaultConfig:  # pylint: disable=too-many-instance-attributes
    """One vault as the server runs it, with every inherited setting
    filled in from the server's environment only. `Settings.vault_configs()`
    builds these; the app's stored preferences are applied on top of them
    while the server runs (`settings_store.py`)."""

    name: str
    root: Path
    index_path: Path
    read_only: bool
    daily_note_folder: str
    templates_folder: str
    link_format: LinkFormat
    # Vault-relative path of the note the web app opens at the vault's
    # front address; empty means the tag browser.
    home_note: str
    # The main vault (`CEREBRUM_VAULT_PATH`), which keeps the bare
    # addresses.
    is_default: bool
    # What an account without an access rule here gets:
    # `CEREBRUM_MAIN_VAULT_ACCESS` for the main vault, `none` for any other.
    # Admins always get `write`; see `accounts/vault_access.py`.
    access_without_rule: AccessLevel
    # Whether every save is kept (`history/`). Never for a read-only vault.
    history: bool = False


class Settings(BaseSettings):
    app_env: str = "development"
    app_name: str = "Cerebrum"
    # How much Cerebrum's own code logs (uvicorn's request log is separate).
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    cerebrum_vault_path: Path = Path("./vault")
    # Where the derived index and the accounts database live. Unset means
    # `<vault>/.cerebrum/`. Setting them puts that state outside the vault,
    # e.g. when the vault is a checkout some other tool owns.
    cerebrum_index_path: Path | None = None
    cerebrum_auth_db_path: Path | None = None
    # Serve the vault without ever writing to it: note and attachment
    # writes are refused, MCP write tools aren't offered, and an external
    # rename is indexed without relinking. Requires both paths above to be
    # outside the vault.
    cerebrum_vault_read_only: bool = False
    # The main vault's name, shown in the vault switcher and used to pick
    # it by name. Blank means `default`.
    cerebrum_vault_name: str = _DEFAULT_VAULT_NAME
    # Vaults served next to the main one, as a JSON list of objects with
    # `name` and `path` and the optional per-vault keys of `ExtraVault`.
    # Blank means none. `NoDecode`: pydantic-settings would otherwise
    # JSON-decode the raw value itself, and fail on the blank a compose
    # `${VAR:-}` passthrough gives, before `_parse_vault_list` sees it.
    cerebrum_vaults: Annotated[list[ExtraVault], NoDecode] = []
    # What an account gets on the main vault when no access rule names it:
    # `write` (every account, as before rules existed), `read` or `none`.
    # Admins always get `write`, and the other vaults give nothing without
    # a rule. Blank means `write`.
    cerebrum_main_vault_access: AccessLevel = "write"
    # Off: an admin reads a vault through a rule like others, or with emergency
    # access for some hours. It still manages every vault.
    cerebrum_admins_use_every_vault: bool = True
    # Record every note change and admin action in the accounts database
    # (`activity.py`). Off by default.
    cerebrum_activity_log: bool = False
    # Days the activity log keeps an entry; older ones are deleted once a
    # day. Blank keeps everything.
    cerebrum_activity_retention_days: int | None = None
    # The longest a new API token may last, in days; 0 sets no limit.
    cerebrum_token_max_days: int = Field(0, ge=0, le=36_500)
    # Days a deleted note stays in the vault's `.trash/` before it is removed
    # for good (`notes/trash.py`). 0 deletes notes for good at once.
    cerebrum_trash_retention_days: int = Field(30, ge=0, le=36_500)
    # Keep every version of every note in a git repository beside the vault's
    # index (`history/`). A vault's own `history` key wins over it.
    cerebrum_history: bool = False
    # Days a replaced version is kept; 0 keeps every one.
    cerebrum_history_retention_days: int = Field(365, ge=0, le=36_500)
    # The folder admins create vaults in from the app (`<base>/<name>`,
    # `vault_registry.py`). Blank means vaults can't be created at runtime.
    cerebrum_vaults_dir: Path | None = None

    # Web origins allowed to call the API from a browser on another origin.
    # Unset, it is the Vite dev server in development and nothing in
    # production (`allowed_cors_origins`): the app itself is same-origin
    # behind nginx, and any page on localhost:5173 could otherwise call the
    # API with the user's session.
    cors_origins: list[str] | None = None

    mcp_enabled: bool = True
    # Serve `/metrics`, to anyone who reaches the backend itself: the bundled
    # proxy doesn't forward it.
    cerebrum_metrics: bool = False

    # Search by meaning next to the keyword search (`search/`). It asks an
    # OpenAI-compatible embeddings endpoint (Cerebrum's own optional embedder
    # image, or any service such as Ollama or vLLM) for vectors. Unset, search
    # is keyword-only and no request is ever made. A blank value counts as
    # unset, so a compose `${VAR:-}` passthrough leaves it off.
    cerebrum_embeddings_url: str | None = None
    # The model name sent with each request; also recorded with every stored
    # vector, so changing it re-embeds the notes.
    cerebrum_embeddings_model: str = _EMBEDDINGS_DEFAULTS["model"]
    # Sent as `Authorization: Bearer ...` when set.
    cerebrum_embeddings_api_key: SecretStr | None = None
    # Put before the text of a search query and of a note. E5 models need
    # these two; a model without prefixes sets both blank (blank is kept).
    cerebrum_embeddings_query_prefix: str = _EMBEDDINGS_DEFAULTS["query_prefix"]
    cerebrum_embeddings_passage_prefix: str = _EMBEDDINGS_DEFAULTS["passage_prefix"]
    # Seconds one embeddings request may take before search carries on
    # without it.
    cerebrum_embeddings_timeout_seconds: float = 20.0
    # Off keeps the MCP search-notes tool keyword-only while the web app's
    # search (`/api/search`) still matches by meaning. On recall tests,
    # agents searching for themselves found less with meaning on, while a
    # hook that searches the REST API for them found more. Nothing changes
    # while search by meaning is off.
    cerebrum_mcp_search_by_meaning: bool = True

    # No defaults, deliberately: unlike the rest of this class, these two
    # gate real authentication (JWT signing, the initial-admin setup flow)
    # -- a fallback default would mean every fresh install shares the same
    # guessable secret until someone remembers to override it.
    auth_jwt_secret: SecretStr
    auth_setup_token: SecretStr
    auth_access_token_ttl_minutes: int = 10
    auth_refresh_token_ttl_days: int = 30
    # Whether the session cookie goes over HTTPS only. Unset follows how each
    # browser comes in (`api/auth.py`).
    auth_cookie_secure: bool | None = None

    watcher_enabled: bool = True
    watcher_debounce_ms: int = 400
    # How often to look, with WATCHFILES_FORCE_POLLING.
    watcher_poll_interval_ms: int = Field(300, ge=50, le=600_000)
    watcher_backstop_interval_seconds: int = 300
    watcher_rename_pairing_window_seconds: int = 30

    max_attachment_size_bytes: int = 10_000_000

    # Vault-relative folders the web app uses: "Today" creates daily notes
    # in the first, the "+ New note" template picker lists notes under the
    # second. Served to clients by `GET /api/vault-settings` -- read at
    # runtime, not baked into the frontend build, so prebuilt images and
    # the desktop app (which bundles its own copy of the frontend) follow
    # whatever the server is configured with.
    cerebrum_daily_note_folder: str = DEFAULT_DAILY_NOTE_FOLDER
    cerebrum_templates_folder: str = DEFAULT_TEMPLATES_FOLDER
    # The older names of those two (`VITE_DAILY_NOTE_FOLDER`,
    # `VITE_TEMPLATES_FOLDER`), used when the `CEREBRUM_*` one is blank.
    # Read only through `_record_what_the_environment_set`.
    vite_daily_note_folder: str = ""
    vite_templates_folder: str = ""

    # How this vault's notes link to each other: the form the editor's `[[`
    # picker inserts and MCP tools ask agents to write. Both forms are
    # always read; this only picks which one gets written.
    cerebrum_link_format: LinkFormat = DEFAULT_LINK_FORMAT

    # Vault-relative path of the note the web app opens when the vault is
    # opened (`index.md`); blank keeps the tag browser as the front page.
    # Served by `GET /api/vault-settings`.
    cerebrum_home_note: str = ""

    # The IANA time zone (e.g. `Europe/Rome`) whose today the MCP task
    # tools use when an assistant gives no date. Blank means the server's
    # local zone, which in the Docker image is UTC. The web app always
    # sends the device's own date instead.
    cerebrum_timezone: str = ""

    # Sign-in through one OpenID Connect provider (Keycloak, Authentik,
    # Pocket ID, Google, ...). On when the issuer, client id and client
    # secret are all set, off when none are; anything in between fails
    # startup. A blank value counts as unset, so a compose `${VAR:-}`
    # passthrough can't half-enable it.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    # The `<name>` in "Sign in with <name>".
    oidc_provider_name: str = _OIDC_DEFAULTS["oidc_provider_name"]
    oidc_scopes: str = _OIDC_DEFAULTS["oidc_scopes"]
    # Members of this provider group are admins; empty means the provider
    # never grants or removes admin.
    oidc_admin_group: str = ""
    oidc_groups_claim: str = _OIDC_DEFAULTS["oidc_groups_claim"]
    # How long the groups a sign-in brought give access to vaults. Another
    # sign-in renews it.
    oidc_group_access_days: int = Field(30, ge=1, le=3650)
    # Accept an `http://` issuer on any host, not just loopback. For test
    # stacks only: the ID token and client secret cross the network in the
    # clear.
    oidc_allow_insecure_issuer: bool = False
    # Off: only admins, and accounts not yet linked to the provider, may
    # sign in with a password, and invites are redeemed through the
    # provider. Needs a provider configured.
    auth_password_login: bool = True

    # `hide_input_in_errors`: a startup validation error would otherwise
    # print every raw input, secrets such as `oidc_client_secret` included.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", hide_input_in_errors=True
    )

    # Which variable set each app-editable field, by field name; a field
    # that is missing here was blank or absent. Filled in by
    # `_record_what_the_environment_set`.
    _set_by: dict[str, str] = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _record_what_the_environment_set(
        cls, data: Any, handler: ModelWrapValidatorHandler[Settings]
    ) -> Settings:
        """Note which of the app-editable fields were given a non-blank
        value, by the process environment, the `.env` file or a constructor
        argument alike, and which variable gave it. A blank folder falls back
        to its legacy `VITE_*` name here, before the field validators run."""
        set_by: dict[str, str] = {}
        if isinstance(data, dict):
            data = dict(data)
            for name in _APP_EDITABLE_FIELDS:
                legacy = _LEGACY_FOLDER_FIELDS.get(name)
                if _is_set(data.get(name)):
                    set_by[name] = name.upper()
                elif legacy is not None and _is_set(data.get(legacy)):
                    set_by[name] = legacy.upper()
                    data[name] = data[legacy]
        settings = handler(data)
        settings._set_by = set_by  # pylint: disable=protected-access
        return settings

    @field_validator("cerebrum_daily_note_folder", "cerebrum_templates_folder")
    @classmethod
    def _normalize_vault_folder(cls, value: str, info: ValidationInfo) -> str:
        """See `clean_vault_folder`; nothing left means the default."""
        assert info.field_name is not None
        return clean_vault_folder(value, info.field_name) or (
            DEFAULT_DAILY_NOTE_FOLDER
            if info.field_name == "cerebrum_daily_note_folder"
            else DEFAULT_TEMPLATES_FOLDER
        )

    @field_validator("cerebrum_home_note")
    @classmethod
    def _normalize_home_note(cls, value: str) -> str:
        return clean_home_note(value, "CEREBRUM_HOME_NOTE")

    @field_validator("cerebrum_vault_name")
    @classmethod
    def _require_valid_vault_name(cls, value: str) -> str:
        """Trim surrounding spaces; blank means `default`."""
        name = value.strip() or _DEFAULT_VAULT_NAME
        if not _VAULT_NAME.match(name):
            raise ValueError(
                f"CEREBRUM_VAULT_NAME must be {_VAULT_NAME_RULE}, got {value!r}"
            )
        return name

    @field_validator("cerebrum_vaults", mode="before")
    @classmethod
    def _parse_vault_list(cls, value: object) -> object:
        """Blank means no extra vaults; anything else must be a JSON list.
        An already-parsed list (passed to the constructor) is kept."""
        if not isinstance(value, str):
            return value
        if not value.strip():
            return []
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"CEREBRUM_VAULTS must be a JSON list of vaults, not valid JSON: {exc}"
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError(
                'CEREBRUM_VAULTS must be a JSON list, like [{"name": "work", '
                '"path": "/data/vaults/work"}]'
            )
        return parsed

    @field_validator("cerebrum_index_path", "cerebrum_auth_db_path", mode="before")
    @classmethod
    def _blank_path_means_default(cls, value: object) -> object:
        """A blank value means the default location. Compose passes an unset
        variable through as an empty string, which would otherwise become
        `Path(".")` and fail startup."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        """Ignore case and surrounding spaces; blank means the default.
        Anything else that isn't a standard level fails startup."""
        if isinstance(value, str):
            return value.strip().upper() or "INFO"
        return value

    @field_validator("cerebrum_link_format", mode="before")
    @classmethod
    def _normalize_link_format(cls, value: object) -> object:
        """Ignore case and surrounding spaces; blank means the default.
        Anything else that isn't `markdown` or `wikilink` fails startup."""
        if isinstance(value, str):
            return value.strip().lower() or DEFAULT_LINK_FORMAT
        return value

    @field_validator("cerebrum_activity_log", mode="before")
    @classmethod
    def _blank_activity_log_means_off(cls, value: object) -> object:
        """A blank value (compose passes one when the variable is unset)
        means the default, off."""
        if isinstance(value, str) and not value.strip():
            return False
        return value

    @field_validator("cerebrum_main_vault_access", mode="before")
    @classmethod
    def _normalize_main_vault_access(cls, value: object) -> object:
        """Ignore case and surrounding spaces; blank means `write`. Anything
        else that isn't `write`, `read` or `none` fails startup."""
        if isinstance(value, str):
            return value.strip().lower() or "write"
        return value

    @field_validator("cerebrum_vaults_dir", mode="before")
    @classmethod
    def _blank_vaults_dir_means_off(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("cerebrum_activity_retention_days", mode="before")
    @classmethod
    def _blank_retention_keeps_everything(cls, value: object) -> object:
        """A blank value (compose passes one when the variable is unset)
        means no limit; anything else must be a whole number of days of at
        least 1."""
        if isinstance(value, str):
            value = value.strip() or None
        return value

    @field_validator("cerebrum_activity_retention_days")
    @classmethod
    def _require_positive_retention(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("must be at least 1 day, or blank to keep everything")
        return value

    @field_validator("auth_cookie_secure", mode="before")
    @classmethod
    def _blank_cookie_flag_follows_the_scheme(cls, value: object) -> object:
        return value if _is_set(value) else None

    @field_validator("cerebrum_token_max_days", mode="before")
    @classmethod
    def _blank_token_days_mean_no_limit(cls, value: object) -> object:
        return value if _is_set(value) else 0

    @field_validator("cerebrum_trash_retention_days", mode="before")
    @classmethod
    def _blank_trash_retention_is_the_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return 30
        return value

    @field_validator("cerebrum_history", mode="before")
    @classmethod
    def _blank_history_means_off(cls, value: object) -> object:
        return value if _is_set(value) else False

    @field_validator("cerebrum_history_retention_days", mode="before")
    @classmethod
    def _blank_history_retention_is_the_default(cls, value: object) -> object:
        return value if _is_set(value) else 365

    @field_validator("cerebrum_timezone")
    @classmethod
    def _require_known_timezone(cls, value: str) -> str:
        """Trim surrounding spaces; blank means the local zone. A name
        `zoneinfo` doesn't know fails startup, rather than the first task
        an assistant ticks."""
        name = value.strip()
        if not name:
            return ""
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                "CEREBRUM_TIMEZONE must be an IANA time zone name like "
                f"'Europe/Rome' or 'UTC', got {value!r}"
            ) from exc
        return name

    @field_validator(
        "oidc_issuer",
        "oidc_client_id",
        "oidc_client_secret",
        "cerebrum_embeddings_url",
        "cerebrum_embeddings_api_key",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value: object) -> object:
        """Trim surrounding spaces; nothing left means unset."""
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator(
        "oidc_provider_name", "oidc_scopes", "oidc_groups_claim", "oidc_admin_group"
    )
    @classmethod
    def _blank_oidc_text_means_default(cls, value: str, info: ValidationInfo) -> str:
        """Trim surrounding spaces; nothing left means the default."""
        assert info.field_name is not None
        return value.strip() or _OIDC_DEFAULTS.get(info.field_name, "")

    @field_validator("oidc_group_access_days", mode="before")
    @classmethod
    def _blank_group_days_mean_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return 30
        return value

    @field_validator("cerebrum_embeddings_model")
    @classmethod
    def _blank_embeddings_model_means_default(cls, value: str) -> str:
        """Trim surrounding spaces; nothing left means the default."""
        return value.strip() or _EMBEDDINGS_DEFAULTS["model"]

    @field_validator("cerebrum_embeddings_url")
    @classmethod
    def _require_http_embeddings_url(cls, value: str | None) -> str | None:
        """An http(s) address, without a trailing slash."""
        if value is None:
            return None
        if urlsplit(value).scheme not in ("http", "https"):
            raise ValueError(
                "CEREBRUM_EMBEDDINGS_URL must be an http:// or https:// address, "
                f"got {value!r}"
            )
        return value.rstrip("/")

    @field_validator("cerebrum_embeddings_timeout_seconds")
    @classmethod
    def _positive_embeddings_timeout(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS must be above 0")
        return value

    @model_validator(mode="after")
    def _keep_index_and_accounts_apart(self) -> Settings:
        """The index is a disposable cache (deleting it is always safe);
        the accounts database is not. Sharing one file would make that
        advice delete every account."""
        if self.index_path.resolve() == self.auth_db_path.resolve():
            raise ValueError(
                "CEREBRUM_INDEX_PATH and CEREBRUM_AUTH_DB_PATH must be different "
                f"files, both are {self.index_path}"
            )
        return self

    @model_validator(mode="after")
    def _keep_state_out_of_a_read_only_vault(self) -> Settings:
        """A read-only vault must not hold the index or the accounts
        database: SQLite writes to them (and their -wal/-shm files) on
        every request, which would still be Cerebrum writing into it."""
        if not self.cerebrum_vault_read_only:
            return self
        vault = self.cerebrum_vault_path.resolve()
        for env_name, path in (
            ("CEREBRUM_INDEX_PATH", self.index_path),
            ("CEREBRUM_AUTH_DB_PATH", self.auth_db_path),
        ):
            if path.resolve().is_relative_to(vault):
                raise ValueError(
                    f"CEREBRUM_VAULT_READ_ONLY needs {env_name} outside the vault "
                    f"({vault}), got {path}"
                )
        return self

    @model_validator(mode="after")
    def _keep_vaults_apart(self) -> Settings:
        """Each vault is an island with its own name, folder and index.
        Folders that overlap would index the same notes twice, and a
        shared index would mix two vaults. Runs after the main vault's own
        checks above, so those keep their messages."""
        for extra in self.cerebrum_vaults:
            if extra.read_only and extra.index_path is None:
                raise ValueError(
                    f"vault {extra.name!r} is read-only, so its index can't use "
                    "the default location inside it -- set index_path for this "
                    f"vault to a file outside {extra.path}"
                )
        configs = self.vault_configs()
        auth_db = self.auth_db_path.resolve()
        names: set[str] = set()
        roots: list[tuple[str, Path]] = []
        indexes: dict[Path, str] = {}
        for config in configs:
            if config.name in names:
                raise ValueError(
                    f"vault name {config.name!r} is used more than once (the main "
                    f"vault is {self.cerebrum_vault_name!r}, see CEREBRUM_VAULT_NAME)"
                )
            names.add(config.name)
            root = config.root.resolve()
            for other_name, other_root in roots:
                if root.is_relative_to(other_root) or other_root.is_relative_to(root):
                    raise ValueError(
                        f"vault {config.name!r} ({config.root}) and vault "
                        f"{other_name!r} overlap: vault folders can't be the same "
                        "folder or inside one another"
                    )
            roots.append((config.name, root))
            index = config.index_path.resolve()
            # The main vault's pair is `_keep_index_and_accounts_apart`'s.
            if index == auth_db and not config.is_default:
                raise ValueError(
                    f"vault {config.name!r}: its index_path and "
                    "CEREBRUM_AUTH_DB_PATH must be different files, both are "
                    f"{config.index_path}"
                )
            if index in indexes:
                raise ValueError(
                    f"vault {config.name!r} shares its index file "
                    f"({config.index_path}) with vault {indexes[index]!r}: each "
                    "vault needs its own index_path"
                )
            indexes[index] = config.name
        self._keep_state_out_of_read_only_vaults(configs)
        self._keep_indexes_out_of_other_vaults(configs, roots)
        return self

    @staticmethod
    def _keep_indexes_out_of_other_vaults(
        configs: list[VaultConfig], roots: list[tuple[str, Path]]
    ) -> None:
        """A vault's index may sit in its own folder (the default) but not
        in another vault's, whose scan and watcher would then see every
        index write -- the main vault's index (CEREBRUM_INDEX_PATH)
        included. Runs after the read-only check, which keeps its own
        message for a read-only vault."""
        for config in configs:
            index = config.index_path.resolve()
            setting = "CEREBRUM_INDEX_PATH" if config.is_default else "index_path"
            for other_name, other_root in roots:
                if other_name != config.name and index.is_relative_to(other_root):
                    raise ValueError(
                        f"vault {config.name!r}: its {setting} "
                        f"({config.index_path}) is inside vault {other_name!r} "
                        f"({other_root}) -- put it in vault {config.name!r}'s own "
                        "folder or outside every vault"
                    )

    def _keep_state_out_of_read_only_vaults(self, configs: list[VaultConfig]) -> None:
        """The rule of `_keep_state_out_of_a_read_only_vault`, for every
        read-only vault and every database file."""
        state = [
            (config.name, f"vault {config.name!r}'s index", config.index_path)
            for config in configs
        ]
        state.append(("", "CEREBRUM_AUTH_DB_PATH", self.auth_db_path))
        for config in configs:
            if not config.read_only:
                continue
            root = config.root.resolve()
            for owner, what, path in state:
                if path.resolve().is_relative_to(root):
                    what = "its index" if owner == config.name else what
                    raise ValueError(
                        f"vault {config.name!r} is read-only, so {what} ({path}) "
                        f"must be outside it ({config.root})"
                    )

    @model_validator(mode="after")
    def _require_strong_auth_secrets(self) -> Settings:
        for field_name in ("auth_jwt_secret", "auth_setup_token"):
            secret: SecretStr = getattr(self, field_name)
            if len(secret.get_secret_value().encode("utf-8")) < _MIN_AUTH_SECRET_BYTES:
                raise ValueError(
                    f"{field_name} must be at least {_MIN_AUTH_SECRET_BYTES} bytes "
                    "-- generate one with `openssl rand -hex 32`"
                )
        return self

    @model_validator(mode="after")
    def _require_complete_oidc_provider(self) -> Settings:
        required = {
            "OIDC_ISSUER": self.oidc_issuer,
            "OIDC_CLIENT_ID": self.oidc_client_id,
            "OIDC_CLIENT_SECRET": self.oidc_client_secret,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing and len(missing) < len(required):
            raise ValueError(
                "an OpenID Connect provider needs OIDC_ISSUER, OIDC_CLIENT_ID and "
                f"OIDC_CLIENT_SECRET together -- missing: {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def _require_secure_oidc_issuer(self) -> Settings:
        if self.oidc_allow_insecure_issuer:
            logger.warning(
                "OIDC_ALLOW_INSECURE_ISSUER is on: an http:// OpenID Connect "
                "issuer is accepted on any host. Use it for test stacks only."
            )
        if self.oidc_issuer is None:
            return self
        issuer = urlsplit(self.oidc_issuer)
        if issuer.scheme == "https" and issuer.hostname:
            return self
        if issuer.scheme == "http" and issuer.hostname:
            if issuer.hostname in _LOOPBACK_ISSUER_HOSTS:
                return self
            if self.oidc_allow_insecure_issuer:
                return self
        raise ValueError(
            f"OIDC_ISSUER must be an https:// URL, got {self.oidc_issuer!r} -- "
            "http:// is accepted only for localhost and 127.0.0.1, or on any host "
            "with OIDC_ALLOW_INSECURE_ISSUER=true (test stacks only)"
        )

    @model_validator(mode="after")
    def _require_provider_when_password_login_off(self) -> Settings:
        if not self.auth_password_login and not self.oidc_enabled:
            raise ValueError(
                "AUTH_PASSWORD_LOGIN=false needs an OpenID Connect provider "
                "(OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET) -- "
                "otherwise nobody but admins could sign in"
            )
        return self

    @property
    def mcp_search_by_meaning(self) -> bool:
        """Whether the MCP search-notes tool matches by meaning too."""
        return (
            self.cerebrum_embeddings_url is not None
            and self.cerebrum_mcp_search_by_meaning
        )

    @property
    def oidc_enabled(self) -> bool:
        return (
            self.oidc_issuer is not None
            and self.oidc_client_id is not None
            and self.oidc_client_secret is not None
        )

    def env_var_for(self, field_name: str) -> str | None:
        """The variable that set the app-editable field `field_name` to a
        non-blank value (`CEREBRUM_*`, or the legacy `VITE_*` name of a
        folder), or `None` when it is blank or absent and the field is free
        to be edited in the app."""
        return self._set_by.get(field_name)

    def vault_date(self, moment: datetime) -> date:
        """The day `moment` falls on in the vault's time zone."""
        zone = ZoneInfo(self.cerebrum_timezone) if self.cerebrum_timezone else None
        # `astimezone(None)` converts to the server's local zone.
        return moment.astimezone(zone).date()

    @property
    def index_path(self) -> Path:
        if self.cerebrum_index_path is not None:
            return self.cerebrum_index_path
        return _default_index_path(self.cerebrum_vault_path)

    @property
    def auth_db_path(self) -> Path:
        if self.cerebrum_auth_db_path is not None:
            return self.cerebrum_auth_db_path
        return self.cerebrum_vault_path / ".cerebrum" / "auth.sqlite3"

    def allowed_cors_origins(self) -> list[str]:
        """`cors_origins` when set, else the Vite dev server outside
        production and nothing in production."""
        if self.cors_origins is not None:
            return self.cors_origins
        return [] if self.app_env == "production" else ["http://localhost:5173"]

    def vault_configs(self) -> list[VaultConfig]:
        """Every vault this server serves, the main vault first."""
        main = VaultConfig(
            name=self.cerebrum_vault_name,
            root=self.cerebrum_vault_path,
            index_path=self.index_path,
            read_only=self.cerebrum_vault_read_only,
            daily_note_folder=self.cerebrum_daily_note_folder,
            templates_folder=self.cerebrum_templates_folder,
            link_format=self.cerebrum_link_format,
            home_note=self.cerebrum_home_note,
            is_default=True,
            access_without_rule=self.cerebrum_main_vault_access,
            history=self.cerebrum_history and not self.cerebrum_vault_read_only,
        )
        extras = [
            VaultConfig(
                name=extra.name,
                root=extra.path,
                index_path=extra.index_path or _default_index_path(extra.path),
                read_only=extra.read_only,
                daily_note_folder=extra.daily_note_folder or main.daily_note_folder,
                templates_folder=extra.templates_folder or main.templates_folder,
                link_format=extra.link_format or main.link_format,
                home_note=extra.home_note or "",
                is_default=False,
                access_without_rule="none",
                history=not extra.read_only
                and (self.cerebrum_history if extra.history is None else extra.history),
            )
            for extra in self.cerebrum_vaults
        ]
        return [main, *extras]


@lru_cache
def get_settings() -> Settings:
    return Settings()
