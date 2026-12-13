"""Helpers for tests of the settings an admin can also change in the app
(`settings_store.py`)."""

from __future__ import annotations

import json

import pytest

from cerebrum.settings import Settings

# Every variable that can set one of them, the legacy names included.
APP_EDITABLE_VARIABLES = (
    "CEREBRUM_DAILY_NOTE_FOLDER",
    "CEREBRUM_TEMPLATES_FOLDER",
    "CEREBRUM_LINK_FORMAT",
    "CEREBRUM_HOME_NOTE",
    "CEREBRUM_ACTIVITY_LOG",
    "CEREBRUM_ACTIVITY_RETENTION_DAYS",
    "CEREBRUM_TIMEZONE",
    "CEREBRUM_MAIN_VAULT_ACCESS",
    "VITE_DAILY_NOTE_FOLDER",
    "VITE_TEMPLATES_FOLDER",
)


def settings_with(
    monkeypatch: pytest.MonkeyPatch,
    vaults: list[dict[str, object]] | None = None,
    **env: str,
) -> Settings:
    """Settings for a main vault `default` plus `vaults`, with every
    app-editable variable blank except `env`."""
    for name in APP_EDITABLE_VARIABLES:
        monkeypatch.setenv(name, "")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", "/notes")
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(vaults or []))
    return Settings()  # type: ignore[call-arg]
