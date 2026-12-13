"""What a Reset goes back to (`fallback_value`, `fallback_source`) down the
precedence chain, and the server's own zone name (`server_timezone`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.settings_store import (
    EffectiveField,
    StoredSettings,
    StoredVault,
    VaultPreferences,
    build_effective_settings,
    server_timezone,
)
from tests.settings_support import settings_with


def _work(**keys: str) -> list[dict[str, object]]:
    return [{"name": "work", "path": "/work", **keys}]


def _prefs(
    settings: Any, name: str, stored: StoredVault | None = None
) -> VaultPreferences:
    snapshot = build_effective_settings(
        settings, StoredSettings(vaults={1: stored or StoredVault()}), {name: 1}
    )
    return snapshot.for_name(name)


def _fallback(field: EffectiveField[Any]) -> tuple[object, str]:
    return (field.fallback, field.fallback_source)


# The chain.


def test_the_main_vault_falls_back_to_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch)
    plain = _prefs(settings, "default")
    assert _fallback(plain.daily_note_folder) == ("daily", "default")
    stored = _prefs(settings, "default", StoredVault(daily_note_folder="journal"))
    assert stored.daily_note_folder.value == "journal"
    assert _fallback(stored.daily_note_folder) == ("daily", "default")


def test_a_main_vault_value_stored_over_the_variable_falls_back_to_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch, CEREBRUM_LINK_FORMAT="wikilink")
    locked = _prefs(settings, "default", StoredVault(link_format="markdown"))
    assert (locked.link_format.value, locked.link_format.source) == ("wikilink", "env")
    assert _fallback(locked.link_format) == ("wikilink", "env")


def test_another_vault_falls_back_to_the_main_vaults_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(
        monkeypatch, _work(), CEREBRUM_TEMPLATES_FOLDER="shared-tpl"
    )
    stored = _prefs(settings, "work", StoredVault(templates_folder="mine"))
    assert stored.templates_folder.source == "stored"
    assert _fallback(stored.templates_folder) == ("shared-tpl", "inherited")
    inherited = _prefs(settings, "work")
    assert _fallback(inherited.templates_folder) == ("shared-tpl", "inherited")
    # Nothing set on the main vault: the default.
    bare = _prefs(settings_with(monkeypatch, _work()), "work")
    assert _fallback(bare.templates_folder) == ("templates", "default")


def test_a_vaults_own_key_is_its_own_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(
        monkeypatch,
        _work(templates_folder="blueprints"),
        CEREBRUM_TEMPLATES_FOLDER="shared-tpl",
    )
    work = _prefs(settings, "work", StoredVault(templates_folder="mine"))
    assert work.templates_folder.shadowed == "mine"
    assert _fallback(work.templates_folder) == ("blueprints", "env")


def test_the_home_note_never_falls_back_to_the_main_vaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch, _work(), CEREBRUM_HOME_NOTE="index.md")
    work = _prefs(settings, "work", StoredVault(home_note="start.md"))
    assert _fallback(work.home_note) == ("", "default")
    main = _prefs(settings, "default", StoredVault(home_note="start.md"))
    assert _fallback(main.home_note) == ("index.md", "env")


def test_an_instance_field_falls_back_to_its_variable_or_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = build_effective_settings(settings_with(monkeypatch)).instance
    assert _fallback(plain.activity_retention_days) == (0, "default")
    assert _fallback(plain.timezone) == ("server", "default")
    locked = build_effective_settings(
        settings_with(monkeypatch, CEREBRUM_ACTIVITY_RETENTION_DAYS="30")
    ).instance
    assert _fallback(locked.activity_retention_days) == (30, "env")


# The server's zone.


@pytest.fixture
def set_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str | None], None]]:
    """Sets `TZ` (or removes it) and makes the process notice."""

    def apply(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", value)
        time.tzset()

    yield apply
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("value", ["Europe/Rome", ":Asia/Tokyo", "UTC"])
def test_a_valid_tz_names_the_zone(
    set_tz: Callable[[str | None], None], value: str
) -> None:
    set_tz(value)
    assert server_timezone() == value.removeprefix(":")


def test_without_tz_the_localtime_link_names_the_zone(
    set_tz: Callable[[str | None], None], tmp_path: Path
) -> None:
    set_tz(None)
    target = tmp_path / "usr" / "share" / "zoneinfo" / "Europe" / "Rome"
    target.parent.mkdir(parents=True)
    target.touch()
    link = tmp_path / "localtime"
    link.symlink_to(target)
    assert server_timezone(str(link)) == "Europe/Rome"


def test_a_link_outside_zoneinfo_or_missing_gives_the_offset(
    set_tz: Callable[[str | None], None], tmp_path: Path
) -> None:
    set_tz(None)
    elsewhere = tmp_path / "somewhere"
    elsewhere.touch()
    link = tmp_path / "localtime"
    link.symlink_to(elsewhere)
    for path in (link, tmp_path / "missing"):
        assert server_timezone(str(path)).startswith("UTC")


def test_an_invalid_tz_is_utc_as_the_system_treats_it(
    set_tz: Callable[[str | None], None], tmp_path: Path
) -> None:
    set_tz("Mars/Olympus")
    target = tmp_path / "zoneinfo" / "Europe" / "Rome"
    target.parent.mkdir(parents=True)
    target.touch()
    link = tmp_path / "localtime"
    link.symlink_to(target)
    # The link is ignored: `TZ` overrides it, and an unknown name means UTC.
    assert server_timezone(str(link)) == "UTC"


def test_a_posix_tz_gives_its_offset(set_tz: Callable[[str | None], None]) -> None:
    set_tz("CET-1")
    assert server_timezone() == "UTC+01:00"
    set_tz("EST5")
    assert server_timezone() == "UTC-05:00"


# The API.


def test_the_instance_settings_report_the_servers_zone(
    authenticated_client: TestClient, set_tz: Callable[[str | None], None]
) -> None:
    set_tz("Asia/Tokyo")
    assert (
        authenticated_client.get("/api/instance-settings").json()["server_timezone"]
        == "Asia/Tokyo"
    )
    response = authenticated_client.put(
        "/api/instance-settings", json={"timezone": "Europe/Rome"}
    )
    assert response.json()["server_timezone"] == "Asia/Tokyo"
    assert response.json()["fields"]["timezone"]["fallback_value"] == "server"


@pytest.mark.parametrize(("variable", "reported"), [("", None), ("read", "read")])
def test_the_main_vault_access_variable_is_reported_only_when_it_locks(
    monkeypatch: pytest.MonkeyPatch, variable: str, reported: str | None, request: Any
) -> None:
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", variable)
    # Resolved after the variable is set, so the app starts with it.
    client: TestClient = request.getfixturevalue("authenticated_client")
    body = client.get("/api/instance-settings").json()
    assert body["main_vault_access_env_var"] == (
        "CEREBRUM_MAIN_VAULT_ACCESS" if reported else None
    )
    assert body["main_vault_access"] == (reported or "write")
    assert body["main_vault_access_fallback"] == (reported or "write")
