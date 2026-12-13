"""The effective settings follow the vaults the server serves: published at
startup, and rebuilt when a runtime vault is created, restored or removed (U1;
KTD3, KTD5). Each vault's `runtime.config` follows them."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.auth_db import auth_write_lock
from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.main import create_app
from cerebrum.settings import get_settings
from cerebrum.settings_store import current_settings, rebuild_effective_settings
from tests.mcp_test_support import issue_test_access_token

# The runtime-vault tests' own fixtures, imported so pytest finds them here too.
from tests.test_runtime_vaults import (  # noqa: F401  # pylint: disable=unused-import
    admin,
    vaults_dir,
)
from tests.vault_rows import vault_id


def _app(client: TestClient) -> FastAPI:
    return cast(FastAPI, client.app)


def _store(client: TestClient, sql: str, *params: object) -> None:
    """A write to the accounts database followed by a rebuild, in one
    locked block, the way the settings routes do it."""
    app = _app(client)
    with auth_write_lock, app.state.auth_db:
        app.state.auth_db.execute(sql, params)
        rebuild_effective_settings(app, app.state.auth_db)


def _vault_id(client: TestClient, key: str) -> int:
    auth_db = _app(client).state.auth_db
    with auth_write_lock:
        row = auth_db.execute(
            "SELECT id FROM vaults WHERE key = ? ORDER BY id DESC", (key,)
        ).fetchone()
    return int(row[0])


def test_startup_publishes_the_settings_on_the_holder_and_the_app(
    client: TestClient,
) -> None:
    app = _app(client)
    assert app.state.effective_settings is current_settings()
    assert set(current_settings().vault_ids) == {"default"}


def test_shutdown_clears_the_published_settings(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    app = create_app()
    try:
        with TestClient(app):
            assert app.state.effective_settings is not None
        assert app.state.effective_settings is None
    finally:
        get_settings.cache_clear()


def test_startup_applies_what_was_stored_for_the_main_vault(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = connect_auth_db(vault / ".cerebrum" / "auth.sqlite3")
    main_id = vault_id(seed, "@main")
    with seed:
        seed.execute(
            "INSERT INTO vault_preferences"
            " (vault_id, templates_folder, link_format, home_note)"
            " VALUES (?, 'tpl', 'wikilink', 'start.md')",
            (main_id,),
        )
    seed.close()
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as started:
            config = _app(started).state.vaults["default"].config
            assert (config.templates_folder, config.link_format, config.home_note) == (
                "tpl",
                "wikilink",
                "start.md",
            )
            assert config.daily_note_folder == "daily"
    finally:
        get_settings.cache_clear()


def test_a_rebuild_gives_every_live_vault_a_config_that_follows_the_tables(
    client: TestClient,
) -> None:
    main_id = _vault_id(client, "@main")
    _store(
        client,
        "INSERT INTO vault_preferences (vault_id, daily_note_folder, link_format)"
        " VALUES (?, 'journal', 'wikilink')",
        main_id,
    )
    config = _app(client).state.vaults["default"].config
    assert (config.daily_note_folder, config.link_format) == ("journal", "wikilink")
    assert current_settings() is _app(client).state.effective_settings
    # The route that serves the web app reads the same config.
    token = issue_test_access_token(client)
    response = client.get(
        "/api/vault-settings", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.json()["daily_note_folder"] == "journal"
    assert response.json()["link_format"] == "wikilink"


def test_a_vault_created_after_startup_has_its_preferences_before_any_change(
    admin: TestClient,
) -> None:
    # The main vault's server setting reaches the new vault, its home note
    # does not; the main vault's stored value reaches nothing.
    app = _app(admin)
    main_id = _vault_id(admin, "@main")
    _store(
        admin,
        "INSERT INTO vault_preferences (vault_id, templates_folder, home_note)"
        " VALUES (?, 'main-tpl', 'home.md')",
        main_id,
    )
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    config = app.state.vaults["support"].config
    assert (config.templates_folder, config.home_note) == ("templates", "")
    prefs = current_settings().for_name("support")
    assert prefs.templates_folder.source == "default"
    assert current_settings().vault_ids["support"] == _vault_id(admin, "support")
    assert current_settings().for_name("default").templates_folder.value == "main-tpl"


@pytest.fixture
def wikilink_on_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """The main vault's link format is set on the server; request it
    before `client`."""
    monkeypatch.setenv("CEREBRUM_LINK_FORMAT", "wikilink")


def test_a_created_vault_inherits_the_main_vaults_server_setting(
    wikilink_on_the_server: None, admin: TestClient
) -> None:
    del wikilink_on_the_server
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    assert _app(admin).state.vaults["support"].config.link_format == "wikilink"
    link_format = current_settings().for_name("support").link_format
    assert (link_format.value, link_format.source, link_format.env_var) == (
        "wikilink",
        "inherited",
        "CEREBRUM_LINK_FORMAT",
    )
    # The vault's own stored value still wins over what it inherits.
    _store(
        admin,
        "INSERT INTO vault_preferences (vault_id, link_format) VALUES (?, 'markdown')",
        _vault_id(admin, "support"),
    )
    assert _app(admin).state.vaults["support"].config.link_format == "markdown"
    assert _app(admin).state.vaults["default"].config.link_format == "wikilink"


def test_stored_preferences_survive_a_remove_and_restore(admin: TestClient) -> None:
    assert admin.post("/api/vaults", json={"name": "support"}).status_code == 201
    support_id = _vault_id(admin, "support")
    _store(
        admin,
        "INSERT INTO vault_preferences (vault_id, templates_folder) VALUES (?, 'tpl')",
        support_id,
    )
    assert _app(admin).state.vaults["support"].config.templates_folder == "tpl"

    assert admin.delete("/api/vaults/support").status_code == 204
    assert "support" not in current_settings().vault_ids
    assert support_id not in current_settings().vaults

    assert admin.post("/api/vaults/support/restore").status_code == 200
    assert _app(admin).state.vaults["support"].config.templates_folder == "tpl"
    assert current_settings().vault_ids["support"] == support_id


def test_a_recreated_name_gets_the_new_identitys_preferences_not_the_old(
    admin: TestClient,
) -> None:
    # An env vault taken out of `CEREBRUM_VAULTS` keeps its row, and what was
    # set for it, until a runtime vault takes the name.
    app = _app(admin)
    with auth_write_lock, app.state.auth_db:
        cursor = app.state.auth_db.execute(
            "INSERT INTO vaults (key, source, created_at) VALUES ('team', 'env', ?)",
            (datetime.now(UTC).isoformat(),),
        )
        old_id = cursor.lastrowid
        app.state.auth_db.execute(
            "INSERT INTO vault_preferences (vault_id, templates_folder)"
            " VALUES (?, 'old-tpl')",
            (old_id,),
        )
    assert admin.post("/api/vaults", json={"name": "team"}).status_code == 201

    new_id = current_settings().vault_ids["team"]
    assert new_id != old_id
    assert app.state.vaults["team"].config.templates_folder == "templates"
    assert old_id not in current_settings().vaults


def test_rebuilding_inside_the_callers_lock_does_not_deadlock(
    client: TestClient,
) -> None:
    app = _app(client)
    with auth_write_lock, app.state.auth_db:
        rebuilt = rebuild_effective_settings(app, app.state.auth_db)
    assert rebuilt is app.state.effective_settings
