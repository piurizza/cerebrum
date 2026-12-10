from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from cerebrum.main import create_app
from cerebrum.settings import Settings, VaultConfig, get_settings
from tests.oidc_fake import pin_oidc_env_off

# auth_jwt_secret/auth_setup_token are required settings with no default
# (see settings.py) -- every test below that constructs Settings() for an
# unrelated field must still supply both, or construction fails before
# reaching the field under test.
_VALID_AUTH_ENV = {"AUTH_JWT_SECRET": "x" * 32, "AUTH_SETUP_TOKEN": "y" * 32}


def _set_valid_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _VALID_AUTH_ENV.items():
        monkeypatch.setenv(key, value)


def test_mcp_enabled_defaults_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_ENABLED", raising=False)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        assert get_settings().mcp_enabled is True
    finally:
        get_settings.cache_clear()


def test_mcp_enabled_reads_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_ENABLED", "false")
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        assert get_settings().mcp_enabled is False
    finally:
        get_settings.cache_clear()


def test_auth_secrets_are_secret_str(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert "x" * 32 not in str(settings.auth_jwt_secret)
        assert "x" * 32 not in repr(settings.auth_jwt_secret)
        assert settings.auth_jwt_secret.get_secret_value() == "x" * 32
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("missing_key", ["AUTH_JWT_SECRET", "AUTH_SETUP_TOKEN"])
def test_construction_fails_when_auth_secret_unset(
    monkeypatch: pytest.MonkeyPatch, missing_key: str
) -> None:
    _set_valid_auth_env(monkeypatch)
    monkeypatch.delenv(missing_key, raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("target_key", ["AUTH_JWT_SECRET", "AUTH_SETUP_TOKEN"])
@pytest.mark.parametrize("value", ["", "x" * 31])
def test_construction_fails_when_auth_secret_too_short(
    monkeypatch: pytest.MonkeyPatch, target_key: str, value: str
) -> None:
    _set_valid_auth_env(monkeypatch)
    monkeypatch.setenv(target_key, value)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        get_settings.cache_clear()


def test_construction_succeeds_with_32_byte_auth_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.auth_jwt_secret.get_secret_value() == "x" * 32
        assert settings.auth_setup_token.get_secret_value() == "y" * 32
    finally:
        get_settings.cache_clear()


def test_watcher_settings_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WATCHER_ENABLED", raising=False)
    monkeypatch.delenv("WATCHER_DEBOUNCE_MS", raising=False)
    monkeypatch.delenv("WATCHER_BACKSTOP_INTERVAL_SECONDS", raising=False)
    monkeypatch.delenv("WATCHER_RENAME_PAIRING_WINDOW_SECONDS", raising=False)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.watcher_enabled is True
        assert settings.watcher_debounce_ms == 400
        assert settings.watcher_backstop_interval_seconds == 300
        assert settings.watcher_rename_pairing_window_seconds == 30
    finally:
        get_settings.cache_clear()


def test_watcher_settings_read_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    monkeypatch.setenv("WATCHER_DEBOUNCE_MS", "200")
    monkeypatch.setenv("WATCHER_BACKSTOP_INTERVAL_SECONDS", "60")
    monkeypatch.setenv("WATCHER_RENAME_PAIRING_WINDOW_SECONDS", "10")
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.watcher_enabled is False
        assert settings.watcher_debounce_ms == 200
        assert settings.watcher_backstop_interval_seconds == 60
        assert settings.watcher_rename_pairing_window_seconds == 10
    finally:
        get_settings.cache_clear()


# --- OpenID Connect provider settings ---------------------------------------

_VALID_OIDC_ENV = {
    "OIDC_ISSUER": "https://idp.example/realms/home",
    "OIDC_CLIENT_ID": "cerebrum",
    "OIDC_CLIENT_SECRET": "s3cret",
}


def _set_oidc_env(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    """Start every OIDC test from a clean slate -- none of the OIDC
    variables set -- then apply `overrides` (keys as the env var names)."""
    _set_valid_auth_env(monkeypatch)
    pin_oidc_env_off(monkeypatch)
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)


def _build_settings() -> Settings:
    get_settings.cache_clear()
    try:
        return get_settings()
    finally:
        get_settings.cache_clear()


def _state_paths(monkeypatch: pytest.MonkeyPatch, **env: str) -> tuple[Path, Path]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", "/notes")
    for name in ("CEREBRUM_INDEX_PATH", "CEREBRUM_AUTH_DB_PATH"):
        # Blank, not unset: an unset variable would let backend/.env decide.
        monkeypatch.setenv(name, "")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        return settings.index_path, settings.auth_db_path
    finally:
        get_settings.cache_clear()


def test_oidc_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_oidc_env(monkeypatch)

    settings = _build_settings()

    assert settings.oidc_enabled is False
    assert settings.oidc_issuer is None
    assert settings.oidc_client_id is None
    assert settings.oidc_client_secret is None
    assert settings.oidc_provider_name == "SSO"
    assert settings.oidc_scopes == "openid profile email"
    assert settings.oidc_admin_group == ""
    assert settings.oidc_groups_claim == "groups"
    assert settings.auth_password_login is True
    assert settings.oidc_allow_insecure_issuer is False


def test_oidc_enabled_when_issuer_client_id_and_secret_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(monkeypatch, **_VALID_OIDC_ENV, OIDC_PROVIDER_NAME="Keycloak")

    settings = _build_settings()

    assert settings.oidc_enabled is True
    assert settings.oidc_issuer == "https://idp.example/realms/home"
    assert settings.oidc_client_id == "cerebrum"
    assert settings.oidc_client_secret is not None
    assert settings.oidc_client_secret.get_secret_value() == "s3cret"
    assert "s3cret" not in repr(settings)
    assert settings.oidc_provider_name == "Keycloak"


@pytest.mark.parametrize(
    ("missing", "expected_names"),
    [
        (("OIDC_CLIENT_SECRET",), ["OIDC_CLIENT_SECRET"]),
        (("OIDC_CLIENT_ID",), ["OIDC_CLIENT_ID"]),
        (("OIDC_ISSUER", "OIDC_CLIENT_ID"), ["OIDC_ISSUER", "OIDC_CLIENT_ID"]),
    ],
)
def test_partial_oidc_configuration_fails_naming_the_missing_variables(
    monkeypatch: pytest.MonkeyPatch,
    missing: tuple[str, ...],
    expected_names: list[str],
) -> None:
    present = {k: v for k, v in _VALID_OIDC_ENV.items() if k not in missing}
    _set_oidc_env(monkeypatch, **present)

    with pytest.raises(ValidationError) as exc_info:
        _build_settings()

    message = str(exc_info.value)
    assert f"missing: {', '.join(expected_names)} " in message
    # The configured secret never ends up in the startup error.
    assert "s3cret" not in message


def test_partial_oidc_configuration_counts_a_blank_secret_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(monkeypatch, **{**_VALID_OIDC_ENV, "OIDC_CLIENT_SECRET": "  "})

    with pytest.raises(ValidationError, match="OIDC_CLIENT_SECRET"):
        _build_settings()


def test_blank_oidc_variables_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # A compose `${VAR:-}` passthrough sets every variable to "" -- that
    # must read as "no provider", not as a half-configured one.
    _set_oidc_env(
        monkeypatch,
        OIDC_ISSUER="",
        OIDC_CLIENT_ID="",
        OIDC_CLIENT_SECRET="",
        OIDC_PROVIDER_NAME="",
        OIDC_SCOPES="",
        OIDC_ADMIN_GROUP="",
        OIDC_GROUPS_CLAIM="",
    )

    settings = _build_settings()

    assert settings.oidc_enabled is False
    assert settings.oidc_issuer is None
    assert settings.oidc_provider_name == "SSO"
    assert settings.oidc_scopes == "openid profile email"
    assert settings.oidc_admin_group == ""
    assert settings.oidc_groups_claim == "groups"


def test_blank_issuer_alone_counts_as_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_oidc_env(monkeypatch, OIDC_ISSUER="")

    assert _build_settings().oidc_enabled is False


@pytest.mark.parametrize(
    "issuer",
    [
        "http://idp.example",
        "http://192.168.1.10:8080/realms/x",
        "idp.example/realms/x",
        "ftp://idp.example",
        "https://",
    ],
)
def test_insecure_or_malformed_issuer_fails_startup(
    monkeypatch: pytest.MonkeyPatch, issuer: str
) -> None:
    _set_oidc_env(monkeypatch, **{**_VALID_OIDC_ENV, "OIDC_ISSUER": issuer})

    with pytest.raises(ValidationError, match="OIDC_ISSUER"):
        _build_settings()


@pytest.mark.parametrize(
    "issuer",
    [
        "https://idp.example/realms/x",
        "http://localhost:8080/realms/x",
        "http://127.0.0.1:9000/application/o/cerebrum/",
    ],
)
def test_https_or_loopback_issuer_is_accepted(
    monkeypatch: pytest.MonkeyPatch, issuer: str
) -> None:
    _set_oidc_env(monkeypatch, **{**_VALID_OIDC_ENV, "OIDC_ISSUER": issuer})

    assert _build_settings().oidc_issuer == issuer


def test_http_issuer_on_any_host_is_accepted_with_allow_insecure_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _set_oidc_env(
        monkeypatch,
        **{**_VALID_OIDC_ENV, "OIDC_ISSUER": "http://192.168.1.10:8080/realms/x"},
        OIDC_ALLOW_INSECURE_ISSUER="true",
    )

    with caplog.at_level(logging.WARNING, logger="cerebrum.settings"):
        settings = _build_settings()

    assert settings.oidc_issuer == "http://192.168.1.10:8080/realms/x"
    assert any(
        record.levelno == logging.WARNING
        and "OIDC_ALLOW_INSECURE_ISSUER" in record.getMessage()
        for record in caplog.records
    )


def test_allow_insecure_still_rejects_an_issuer_with_no_scheme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(
        monkeypatch,
        **{**_VALID_OIDC_ENV, "OIDC_ISSUER": "idp.example/realms/x"},
        OIDC_ALLOW_INSECURE_ISSUER="true",
    )

    with pytest.raises(ValidationError, match="OIDC_ISSUER"):
        _build_settings()


def test_password_login_off_without_a_provider_fails_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(monkeypatch, AUTH_PASSWORD_LOGIN="false")

    with pytest.raises(ValidationError, match="AUTH_PASSWORD_LOGIN"):
        _build_settings()


def test_password_login_off_with_a_provider_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_oidc_env(monkeypatch, **_VALID_OIDC_ENV, AUTH_PASSWORD_LOGIN="false")

    settings = _build_settings()

    assert settings.auth_password_login is False
    assert settings.oidc_enabled is True


def test_index_and_accounts_db_default_to_inside_the_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _state_paths(monkeypatch) == (
        Path("/notes/.cerebrum/index.sqlite3"),
        Path("/notes/.cerebrum/auth.sqlite3"),
    )


def test_index_and_accounts_db_paths_read_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _state_paths(
        monkeypatch,
        CEREBRUM_INDEX_PATH="/state/index.sqlite3",
        CEREBRUM_AUTH_DB_PATH="/state/auth.sqlite3",
    ) == (Path("/state/index.sqlite3"), Path("/state/auth.sqlite3"))


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_index_and_accounts_db_paths_mean_the_default(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    # Compose passes an unset `${VAR:-}` through as an empty string.
    assert _state_paths(
        monkeypatch, CEREBRUM_INDEX_PATH=blank, CEREBRUM_AUTH_DB_PATH=blank
    ) == (
        Path("/notes/.cerebrum/index.sqlite3"),
        Path("/notes/.cerebrum/auth.sqlite3"),
    )


def test_index_and_accounts_db_must_be_different_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The index is safe to delete; the accounts database is not.
    with pytest.raises(ValidationError, match="must be different files"):
        _state_paths(
            monkeypatch,
            CEREBRUM_INDEX_PATH="/state/cerebrum.sqlite3",
            CEREBRUM_AUTH_DB_PATH="/state/cerebrum.sqlite3",
        )


def _read_only_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> bool:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", "/notes")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        return get_settings().cerebrum_vault_read_only
    finally:
        get_settings.cache_clear()


def test_vault_is_writable_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CEREBRUM_VAULT_READ_ONLY", raising=False)
    assert _read_only_settings(monkeypatch) is False


def test_read_only_vault_reads_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        _read_only_settings(
            monkeypatch,
            CEREBRUM_VAULT_READ_ONLY="true",
            CEREBRUM_INDEX_PATH="/state/index.sqlite3",
            CEREBRUM_AUTH_DB_PATH="/state/auth.sqlite3",
        )
        is True
    )


@pytest.mark.parametrize(
    ("index_path", "auth_db_path", "named"),
    [
        # Unset means `<vault>/.cerebrum/`, inside the vault.
        ("", "", "CEREBRUM_INDEX_PATH"),
        ("/notes/state/index.sqlite3", "/state/auth.sqlite3", "CEREBRUM_INDEX_PATH"),
        ("/state/index.sqlite3", "", "CEREBRUM_AUTH_DB_PATH"),
        # Resolved before comparing, so `..` can't hide a path in the vault.
        ("/state/index.sqlite3", "/state/../notes/a.sqlite3", "CEREBRUM_AUTH_DB_PATH"),
    ],
)
def test_read_only_vault_refuses_state_inside_the_vault(
    monkeypatch: pytest.MonkeyPatch, index_path: str, auth_db_path: str, named: str
) -> None:
    # SQLite writes -wal/-shm files next to each database, so either one
    # inside the vault would still be Cerebrum writing into it.
    with pytest.raises(ValidationError, match=named):
        _read_only_settings(
            monkeypatch,
            CEREBRUM_VAULT_READ_ONLY="true",
            CEREBRUM_INDEX_PATH=index_path,
            CEREBRUM_AUTH_DB_PATH=auth_db_path,
        )


def test_read_only_vault_accepts_a_sibling_folder_sharing_a_name_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `/notes-state` starts with the string `/notes` but is not inside it.
    assert (
        _read_only_settings(
            monkeypatch,
            CEREBRUM_VAULT_READ_ONLY="true",
            CEREBRUM_INDEX_PATH="/notes-state/index.sqlite3",
            CEREBRUM_AUTH_DB_PATH="/notes-state/auth.sqlite3",
        )
        is True
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("debug", "DEBUG"), (" Warning ", "WARNING"), ("", "INFO"), ("ERROR", "ERROR")],
)
def test_log_level_ignores_case_and_blank_means_info(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    monkeypatch.setenv("LOG_LEVEL", raw)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        assert get_settings().log_level == expected
    finally:
        get_settings.cache_clear()


def test_unknown_log_level_fails_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "verbose")
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            get_settings()
    finally:
        get_settings.cache_clear()


def test_create_app_sets_cerebrum_logging_to_log_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "debug")
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    package_logger = logging.getLogger("cerebrum")
    previous = package_logger.level
    try:
        create_app()
        assert package_logger.level == logging.DEBUG
        assert package_logger.handlers
    finally:
        package_logger.setLevel(previous)
        get_settings.cache_clear()


def _timezone_settings(monkeypatch: pytest.MonkeyPatch, raw: str) -> Settings:
    monkeypatch.setenv("CEREBRUM_TIMEZONE", raw)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        return get_settings()
    finally:
        get_settings.cache_clear()


def test_vault_date_follows_the_configured_time_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _timezone_settings(monkeypatch, " Europe/Rome ")

    assert settings.cerebrum_timezone == "Europe/Rome"
    # 23:30 UTC is already half past midnight in Rome (UTC+1 once summer
    # time ended on 25 October).
    assert settings.vault_date(datetime(2026, 10, 26, 23, 30, tzinfo=UTC)) == date(
        2026, 10, 27
    )


def test_blank_time_zone_means_the_servers_local_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _timezone_settings(monkeypatch, "  ")
    assert settings.cerebrum_timezone == ""
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "America/New_York")
            time.tzset()
            # 02:00 UTC is still the evening before in New York.
            moment = datetime(2026, 10, 27, 2, 0, tzinfo=UTC)
            assert settings.vault_date(moment) == date(2026, 10, 26)
    finally:
        time.tzset()


@pytest.mark.parametrize("raw", ["Mars/Olympus_Mons", "../etc/passwd", "Rome"])
def test_unknown_time_zone_fails_startup(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    with pytest.raises(ValidationError, match="CEREBRUM_TIMEZONE must be an IANA"):
        _timezone_settings(monkeypatch, raw)


# Extra vaults (`CEREBRUM_VAULTS`) and the main vault's name.

_MAIN = VaultConfig(
    name="default",
    root=Path("/notes"),
    index_path=Path("/notes/.cerebrum/index.sqlite3"),
    read_only=False,
    daily_note_folder="daily",
    templates_folder="templates",
    link_format="markdown",
    home_note="",
    is_default=True,
    access_without_rule="write",
)


def _vault_settings(
    monkeypatch: pytest.MonkeyPatch,
    vaults: list[dict[str, object]] | str = "",
    **env: str,
) -> Settings:
    """Settings for a main vault at `/notes` plus `vaults`, given as the
    JSON list `CEREBRUM_VAULTS` holds or as its raw text."""
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", "/notes")
    monkeypatch.setenv(
        "CEREBRUM_VAULTS", vaults if isinstance(vaults, str) else json.dumps(vaults)
    )
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _set_valid_auth_env(monkeypatch)
    get_settings.cache_clear()
    try:
        return get_settings()
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_vault_list_means_only_the_main_vault(
    monkeypatch: pytest.MonkeyPatch, blank: str
) -> None:
    # Compose passes an unset `${CEREBRUM_VAULTS:-}` through as "".
    settings = _vault_settings(monkeypatch, blank)
    assert not settings.cerebrum_vaults
    assert settings.vault_configs() == [_MAIN]


def test_unset_vault_list_means_only_the_main_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CEREBRUM_VAULTS", raising=False)
    monkeypatch.delenv("CEREBRUM_VAULT_NAME", raising=False)
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", "/notes")
    _set_valid_auth_env(monkeypatch)
    assert Settings(_env_file=None).vault_configs() == [_MAIN]


def test_vault_config_is_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    config = _vault_settings(monkeypatch).vault_configs()[0]
    with pytest.raises(FrozenInstanceError):
        config.name = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("raw", "expected"), [("personal", "personal"), (" ", "default")]
)
def test_main_vault_name_reads_from_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    settings = _vault_settings(monkeypatch, CEREBRUM_VAULT_NAME=raw)
    assert settings.cerebrum_vault_name == expected
    assert settings.vault_configs()[0].name == expected


@pytest.mark.parametrize("raw", ["Personal", "my notes", "a/b", "-x", "x" * 65])
def test_bad_main_vault_name_fails_startup(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    # The name goes into addresses (`/v/<name>/`) and MCP arguments.
    with pytest.raises(ValidationError, match="CEREBRUM_VAULT_NAME"):
        _vault_settings(monkeypatch, CEREBRUM_VAULT_NAME=raw)


def test_extra_vaults_follow_the_main_vault_in_order_and_inherit_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _vault_settings(
        monkeypatch,
        [
            {"name": "work", "path": "/work"},
            {
                "name": "archive_2",
                "path": "/archive",
                "read_only": True,
                "index_path": "/state/archive.sqlite3",
                "daily_note_folder": "/log/",
                "templates_folder": "tpl",
                "link_format": " Markdown ",
                "home_note": " /start ",
            },
        ],
        CEREBRUM_DAILY_NOTE_FOLDER="journal",
        CEREBRUM_LINK_FORMAT="wikilink",
    )
    main, work, archive = settings.vault_configs()
    assert main.name == "default"
    assert main.is_default
    assert work == VaultConfig(
        name="work",
        root=Path("/work"),
        index_path=Path("/work/.cerebrum/index.sqlite3"),
        read_only=False,
        daily_note_folder="journal",
        templates_folder="templates",
        link_format="wikilink",
        home_note="",
        is_default=False,
        access_without_rule="none",
    )
    assert archive == VaultConfig(
        name="archive_2",
        root=Path("/archive"),
        index_path=Path("/state/archive.sqlite3"),
        read_only=True,
        daily_note_folder="log",
        templates_folder="tpl",
        link_format="markdown",
        home_note="start.md",
        is_default=False,
        access_without_rule="none",
    )


@pytest.mark.parametrize("name", ["Work", "a/b", "", "-work", "x" * 65, "wörk"])
def test_bad_extra_vault_name_fails_naming_it(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    with pytest.raises(ValidationError, match=re.escape(repr(name))):
        _vault_settings(monkeypatch, [{"name": name, "path": "/work"}])


@pytest.mark.parametrize(
    ("vaults", "env"),
    [
        ([{"name": "work", "path": "/a"}, {"name": "work", "path": "/b"}], {}),
        ([{"name": "default", "path": "/a"}], {}),
        ([{"name": "personal", "path": "/a"}], {"CEREBRUM_VAULT_NAME": "personal"}),
    ],
)
def test_duplicate_vault_name_fails(
    monkeypatch: pytest.MonkeyPatch,
    vaults: list[dict[str, object]],
    env: dict[str, str],
) -> None:
    name = str(vaults[-1]["name"])
    with pytest.raises(ValidationError, match=f"'{name}'.*more than once"):
        _vault_settings(monkeypatch, vaults, **env)


@pytest.mark.parametrize(
    "paths",
    [
        # Equal roots, also when `..` disguises one.
        ["/work", "/work"],
        ["/work", "/elsewhere/../work"],
        # Nested either way round.
        ["/work", "/work/sub"],
        ["/work/sub", "/work"],
        # Equal to, inside, or containing the main vault at `/notes`.
        ["/notes"],
        ["/notes/work"],
        ["/"],
    ],
)
def test_overlapping_vault_folders_fail(
    monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    vaults = [{"name": f"v{i}", "path": path} for i, path in enumerate(paths)]
    with pytest.raises(ValidationError, match=f"'v{len(paths) - 1}'.*overlap"):
        _vault_settings(monkeypatch, vaults)


def test_sibling_vault_folders_sharing_a_name_prefix_are_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `/notes-work` starts with the string `/notes` but is not inside it.
    settings = _vault_settings(monkeypatch, [{"name": "work", "path": "/notes-work"}])
    assert [config.name for config in settings.vault_configs()] == ["default", "work"]


@pytest.mark.parametrize(
    ("vaults", "env"),
    [
        (
            [
                {"name": "a", "path": "/a", "index_path": "/state/shared.sqlite3"},
                {"name": "b", "path": "/b", "index_path": "/state/shared.sqlite3"},
            ],
            {},
        ),
        (
            [
                {
                    "name": "b",
                    "path": "/b",
                    "index_path": "/notes/.cerebrum/index.sqlite3",
                }
            ],
            {},
        ),
        (
            [{"name": "b", "path": "/b", "index_path": "/state/../state/main.sqlite3"}],
            {"CEREBRUM_INDEX_PATH": "/state/main.sqlite3"},
        ),
    ],
)
def test_vaults_sharing_an_index_fail(
    monkeypatch: pytest.MonkeyPatch,
    vaults: list[dict[str, object]],
    env: dict[str, str],
) -> None:
    with pytest.raises(ValidationError, match="'b'.*index"):
        _vault_settings(monkeypatch, vaults, **env)


def test_extra_vault_index_must_not_be_the_accounts_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The index is safe to delete; the accounts database is not.
    with pytest.raises(ValidationError, match="'work'.*CEREBRUM_AUTH_DB_PATH"):
        _vault_settings(
            monkeypatch,
            [{"name": "work", "path": "/work", "index_path": "/state/auth.sqlite3"}],
            CEREBRUM_AUTH_DB_PATH="/state/auth.sqlite3",
        )


def test_read_only_extra_vault_needs_an_index_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Its default index would sit inside it.
    with pytest.raises(ValidationError, match="'archive'.*set index_path"):
        _vault_settings(
            monkeypatch, [{"name": "archive", "path": "/archive", "read_only": True}]
        )


@pytest.mark.parametrize(
    ("index_path", "auth_db_path"),
    [
        ("/archive/state/index.sqlite3", "/state/auth.sqlite3"),
        ("/state/archive.sqlite3", "/archive/auth.sqlite3"),
        # Resolved before comparing, so `..` can't hide a path in the vault.
        ("/state/../archive/index.sqlite3", "/state/auth.sqlite3"),
    ],
)
def test_read_only_extra_vault_refuses_state_inside_it(
    monkeypatch: pytest.MonkeyPatch, index_path: str, auth_db_path: str
) -> None:
    with pytest.raises(ValidationError, match="'archive'.*read-only"):
        _vault_settings(
            monkeypatch,
            [
                {
                    "name": "archive",
                    "path": "/archive",
                    "read_only": True,
                    "index_path": index_path,
                }
            ],
            CEREBRUM_AUTH_DB_PATH=auth_db_path,
        )


def test_read_only_main_vault_refuses_an_extra_vault_index_inside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="'default'.*read-only"):
        _vault_settings(
            monkeypatch,
            [{"name": "work", "path": "/work", "index_path": "/notes/work.sqlite3"}],
            CEREBRUM_VAULT_READ_ONLY="true",
            CEREBRUM_INDEX_PATH="/state/index.sqlite3",
            CEREBRUM_AUTH_DB_PATH="/state/auth.sqlite3",
        )


@pytest.mark.parametrize(
    ("index_path", "inside"),
    [
        ("/notes/work.sqlite3", "'default'"),
        ("/notes/deep/../state/work.sqlite3", "'default'"),
        ("/archive/work.sqlite3", "'archive'"),
    ],
)
def test_extra_vault_index_must_not_be_inside_another_vault(
    monkeypatch: pytest.MonkeyPatch, index_path: str, inside: str
) -> None:
    # The other vault's scan and watcher would see every index write.
    with pytest.raises(ValidationError, match=f"'work'.*inside vault {inside}"):
        _vault_settings(
            monkeypatch,
            [
                {"name": "work", "path": "/work", "index_path": index_path},
                {"name": "archive", "path": "/archive"},
            ],
        )


def test_main_vault_index_must_not_be_inside_an_extra_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same reason as above: `work`'s scan and watcher would see every
    # write to the main vault's index.
    with pytest.raises(
        ValidationError,
        match=r"'default'.*CEREBRUM_INDEX_PATH.*inside vault 'work'",
    ):
        _vault_settings(
            monkeypatch,
            [{"name": "work", "path": "/work"}],
            CEREBRUM_INDEX_PATH="/work/state/index.sqlite3",
        )


def test_extra_vault_index_may_be_inside_its_own_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _vault_settings(
        monkeypatch,
        [{"name": "work", "path": "/work", "index_path": "/work/state/i.sqlite3"}],
    )
    assert settings.vault_configs()[1].index_path == Path("/work/state/i.sqlite3")


@pytest.mark.parametrize(
    ("entry", "named"),
    [
        ({"name": "work", "path": "/work", "daily_note_folder": "../x"}, "'work'"),
        ({"name": "work", "path": "/work", "templates_folder": ".hidden"}, "'work'"),
        ({"name": "work", "path": "/work", "link_format": "html"}, "link_format"),
        ({"name": "work", "path": " "}, "'work'"),
        ({"name": "work"}, "path"),
        # A misspelt key must not silently drop a setting such as read-only.
        ({"name": "work", "path": "/work", "readonly": True}, "readonly"),
    ],
)
def test_bad_extra_vault_entry_fails(
    monkeypatch: pytest.MonkeyPatch, entry: dict[str, object], named: str
) -> None:
    with pytest.raises(ValidationError, match=named):
        _vault_settings(monkeypatch, [entry])


@pytest.mark.parametrize("raw", ["work", "[{", '{"name": "work", "path": "/work"}'])
def test_vault_list_that_is_not_a_json_list_fails(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    with pytest.raises(ValidationError, match="CEREBRUM_VAULTS"):
        _vault_settings(monkeypatch, raw)


def test_blank_extra_vault_folders_and_index_inherit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (_, work) = _vault_settings(
        monkeypatch,
        [
            {
                "name": "work",
                "path": "/work",
                "index_path": " ",
                "daily_note_folder": "",
                "link_format": "",
            }
        ],
    ).vault_configs()
    assert work.index_path == Path("/work/.cerebrum/index.sqlite3")
    assert work.daily_note_folder == "daily"
    assert work.link_format == "markdown"


def test_home_note_is_normalized_for_the_main_vault_and_not_inherited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _vault_settings(
        monkeypatch,
        [{"name": "work", "path": "/work"}],
        CEREBRUM_HOME_NOTE=" /moc/Home ",
    )
    main, work = settings.vault_configs()
    assert main.home_note == "moc/Home.md"
    # A note path means nothing in another vault, so it is never inherited.
    assert work.home_note == ""


def test_home_note_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _vault_settings(monkeypatch).vault_configs()[0].home_note == ""


@pytest.mark.parametrize("raw", ["../x.md", "a/./b.md", ".hidden/x.md"])
def test_bad_home_note_fails_startup(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    with pytest.raises(ValidationError, match="CEREBRUM_HOME_NOTE"):
        _vault_settings(monkeypatch, CEREBRUM_HOME_NOTE=raw)
    with pytest.raises(ValidationError, match="home_note"):
        _vault_settings(monkeypatch, [{"name": "work", "path": "/w", "home_note": raw}])


def test_bad_home_note_error_names_a_note_not_a_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="note path like 'index.md'"):
        _vault_settings(monkeypatch, CEREBRUM_HOME_NOTE="../x.md")
