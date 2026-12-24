"""Before 0.9.0 a default saved for the main vault in the app beat
`CEREBRUM_MAIN_VAULT_ACCESS`; now the variable wins. When it is wider than the
saved default, an upgrade widens access, and startup says so once."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.main import create_app
from cerebrum.settings import get_settings
from tests.vault_rows import set_default


def _start(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    stored: str | None,
    variable: str,
) -> list[str]:
    """The warnings startup logs for the main vault's access, with `stored`
    saved as its default before the server starts."""
    seed = connect_auth_db(vault / ".cerebrum" / "auth.sqlite3")
    if stored is not None:
        set_default(seed, "@main", stored)
    seed.close()
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", variable)
    get_settings.cache_clear()
    try:
        with (
            caplog.at_level(logging.WARNING, logger="cerebrum"),
            TestClient(create_app()),
        ):
            pass
    finally:
        get_settings.cache_clear()
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "CEREBRUM_MAIN_VAULT_ACCESS" in record.getMessage()
    ]


def test_a_variable_wider_than_the_saved_default_is_warned_about_once(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (message,) = _start(vault, monkeypatch, caplog, stored="read", variable="write")

    assert "CEREBRUM_MAIN_VAULT_ACCESS is set to 'write'" in message
    assert "'read' default saved" in message
    assert "shadowed" in message


@pytest.mark.parametrize(
    ("stored", "variable"),
    [
        ("write", "read"),
        ("write", "write"),
        (None, "write"),
        ("read", ""),
    ],
)
def test_no_warning_when_the_variable_is_not_wider(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stored: str | None,
    variable: str,
) -> None:
    assert _start(vault, monkeypatch, caplog, stored=stored, variable=variable) == []
