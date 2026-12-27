"""The effective settings (`settings_store.py`): the tables, the precedence
chain per field, inheritance between vaults, and that reading them costs no
query (U1; KTD1-KTD5, KTD8)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.auth_db import AccountsStore
from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.settings import Settings
from cerebrum.settings_store import (
    EffectiveField,
    EffectiveSettings,
    StoredInstance,
    StoredSettings,
    StoredVault,
    VaultPreferences,
    build_effective_settings,
    current_settings,
    read_stored_settings,
)
from tests.accounts_sql import raw, run
from tests.settings_support import APP_EDITABLE_VARIABLES, settings_with


def _work(**keys: str) -> list[dict[str, object]]:
    return [{"name": "work", "path": "/work", **keys}]


# The tables.


def _tables_and_indexes(conn: AccountsStore) -> set[str]:
    return {row[0] for row in run(conn, "SELECT name FROM sqlite_master")}


_NEW = {
    "instance_settings",
    "vault_preferences",
    "idx_activity_vault",
    "idx_activity_user",
}


def test_a_new_database_has_the_tables_and_the_activity_indexes(vault: Path) -> None:
    conn = connect_auth_db(vault / ".cerebrum" / "auth.sqlite3")
    try:
        assert _tables_and_indexes(conn) >= _NEW
        # The one instance row exists, with nothing set in it.
        row = run(conn, "SELECT * FROM instance_settings").fetchall()
        assert [tuple(r)[:4] for r in row] == [(1, None, None, None)]
    finally:
        conn.close()


def test_a_database_from_before_the_tables_gets_them_on_connect(vault: Path) -> None:
    path = vault / ".cerebrum" / "auth.sqlite3"
    old = connect_auth_db(path)
    with old.writing() as conn:
        conn.execute("DROP INDEX idx_activity_vault")
        conn.execute("DROP INDEX idx_activity_user")
        conn.execute("DROP TABLE instance_settings")
        conn.execute("DROP TABLE vault_preferences")
    old.close()
    upgraded = connect_auth_db(path)
    try:
        assert _tables_and_indexes(upgraded) >= _NEW
    finally:
        upgraded.close()


def test_an_upgraded_database_resolves_to_the_defaults_and_the_environment(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An accounts database from before 0.9.0 holds neither table, and the
    effective settings on it are what the environment and the defaults say."""
    path = vault / ".cerebrum" / "auth.sqlite3"
    old = connect_auth_db(path)
    with old.writing() as conn:
        conn.execute("DROP INDEX idx_activity_vault")
        conn.execute("DROP INDEX idx_activity_user")
        conn.execute("DROP TABLE instance_settings")
        conn.execute("DROP TABLE vault_preferences")
        # The release before had run three of the steps.
        conn.execute("PRAGMA user_version = 3")
    assert not _tables_and_indexes(old) & _NEW
    old.close()

    upgraded = connect_auth_db(path)
    try:
        assert _tables_and_indexes(upgraded) >= _NEW
        with upgraded.reading() as conn:
            stored = read_stored_settings(conn)
    finally:
        upgraded.close()
    assert stored.instance == StoredInstance()
    assert not stored.vaults

    defaults = build_effective_settings(settings_with(monkeypatch), stored)
    assert _facts(defaults.instance.activity_log)[:2] == (False, "default")
    assert defaults.activity_retention_days is None
    assert _facts(defaults.instance.timezone)[:2] == ("server", "default")
    assert defaults.zone is None
    main = defaults.for_name("default")
    assert main.daily_note_folder.source == "default"
    assert main.link_format.value == "markdown"
    assert main.home_note.value == ""

    locked = build_effective_settings(
        settings_with(
            monkeypatch,
            CEREBRUM_ACTIVITY_LOG="true",
            CEREBRUM_ACTIVITY_RETENTION_DAYS="30",
            CEREBRUM_LINK_FORMAT="wikilink",
        ),
        stored,
    )
    assert _facts(locked.instance.activity_log)[:2] == (True, "env")
    assert locked.activity_retention_days == 30
    assert locked.for_name("default").link_format.source == "env"


def test_the_tables_refuse_values_outside_their_checks(
    auth_db: AccountsStore,
) -> None:
    for sql in (
        "UPDATE instance_settings SET activity_log = 2",
        "UPDATE instance_settings SET activity_retention_days = -1",
        "INSERT INTO vault_preferences (vault_id, link_format) VALUES (1, 'html')",
        "INSERT INTO instance_settings (id) VALUES (2)",
    ):
        with pytest.raises(sqlite3.IntegrityError), auth_db.writing() as conn:
            conn.execute(sql)


def test_stored_settings_are_read_back_by_vault_id(
    auth_db: AccountsStore,
) -> None:
    with auth_db.writing() as conn:
        conn.execute(
            "UPDATE instance_settings SET activity_log = 1,"
            " activity_retention_days = 0, timezone = 'Europe/Rome'"
        )
        cursor = conn.execute(
            "INSERT INTO vaults (key, source, created_at) VALUES ('work', 'env', 'x')"
        )
        conn.execute(
            "INSERT INTO vault_preferences (vault_id, templates_folder, home_note)"
            " VALUES (?, 'tpl', 'start.md')",
            (cursor.lastrowid,),
        )
    with auth_db.reading() as conn:
        stored = read_stored_settings(conn)
    assert stored.instance == StoredInstance(None, True, 0, "Europe/Rome")
    assert stored.vaults == {
        cursor.lastrowid: StoredVault(templates_folder="tpl", home_note="start.md")
    }


# Instance fields.


def _instance(
    monkeypatch: pytest.MonkeyPatch, stored: StoredInstance, **env: str
) -> EffectiveSettings:
    return build_effective_settings(
        settings_with(monkeypatch, **env), StoredSettings(instance=stored)
    )


@pytest.mark.parametrize(
    ("field", "variable", "env_value", "stored", "default"),
    [
        ("activity_log", "CEREBRUM_ACTIVITY_LOG", "true", False, False),
        ("activity_retention_days", "CEREBRUM_ACTIVITY_RETENTION_DAYS", "30", 90, 0),
        ("timezone", "CEREBRUM_TIMEZONE", "Europe/Rome", "Asia/Tokyo", "server"),
    ],
)
def test_each_instance_field_follows_env_then_stored_then_default(  # pylint: disable=too-many-arguments
    monkeypatch: pytest.MonkeyPatch,
    *,
    field: str,
    variable: str,
    env_value: str,
    stored: object,
    default: object,
) -> None:
    def effective(row: StoredInstance, **env: str) -> EffectiveField[Any]:
        return cast(
            EffectiveField[Any],
            getattr(_instance(monkeypatch, row, **env).instance, field),
        )

    nothing = effective(StoredInstance())
    assert (nothing.value, nothing.source, nothing.env_var) == (
        default,
        "default",
        None,
    )

    row = StoredInstance(**{field: stored})  # type: ignore[arg-type]
    from_row = effective(row)
    assert (from_row.value, from_row.source) == (stored, "stored")
    assert from_row.shadowed is None

    locked = effective(row, **{variable: env_value})
    assert locked.source == "env"
    assert locked.locked
    assert locked.env_var == variable
    assert locked.shadowed == stored
    assert str(locked.value).lower() == env_value.lower()


def test_a_variable_set_to_false_still_locks_the_activity_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _instance(
        monkeypatch, StoredInstance(activity_log=True), CEREBRUM_ACTIVITY_LOG="false"
    ).instance.activity_log
    assert (log.value, log.source, log.shadowed) == (False, "env", True)


def test_a_value_only_in_an_env_file_locks_the_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in APP_EDITABLE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("CEREBRUM_ACTIVITY_RETENTION_DAYS=45\n", encoding="utf-8")
    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    retention = build_effective_settings(
        settings, StoredSettings(StoredInstance(activity_retention_days=7))
    ).instance.activity_retention_days
    assert (retention.value, retention.source, retention.env_var) == (
        45,
        "env",
        "CEREBRUM_ACTIVITY_RETENTION_DAYS",
    )
    assert retention.shadowed == 7


def test_retention_zero_means_keep_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = _instance(monkeypatch, StoredInstance(activity_retention_days=0))
    assert kept.instance.activity_retention_days.value == 0
    assert kept.activity_retention_days is None
    ninety = _instance(monkeypatch, StoredInstance(activity_retention_days=90))
    assert ninety.activity_retention_days == 90
    # Nothing set anywhere is forever too.
    assert _instance(monkeypatch, StoredInstance()).activity_retention_days is None


@pytest.mark.parametrize("days", [36501, 10**12, -1])
def test_a_stored_retention_out_of_range_is_ignored_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, days: int
) -> None:
    with caplog.at_level(logging.WARNING, logger="cerebrum.settings_store"):
        effective = _instance(monkeypatch, StoredInstance(activity_retention_days=days))
    retention = effective.instance.activity_retention_days
    assert (retention.value, retention.source) == (0, "default")
    assert effective.activity_retention_days is None
    assert "stored activity retention" in caplog.text


def test_the_longest_stored_retention_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    effective = _instance(monkeypatch, StoredInstance(activity_retention_days=36500))
    assert effective.activity_retention_days == 36500


def test_timezone_server_is_the_servers_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _instance(monkeypatch, StoredInstance(timezone="server"))
    assert server.zone is None
    moment = datetime(2026, 10, 26, 23, 30, tzinfo=UTC)
    assert server.vault_date(moment) == moment.astimezone().date()
    rome = _instance(monkeypatch, StoredInstance(timezone="Europe/Rome"))
    assert rome.vault_date(moment) == date(2026, 10, 27)
    tokyo = _instance(monkeypatch, StoredInstance(), CEREBRUM_TIMEZONE="Asia/Tokyo")
    assert tokyo.vault_date(moment) == date(2026, 10, 27)


def test_an_unknown_stored_zone_falls_back_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="cerebrum.settings_store"):
        effective = _instance(monkeypatch, StoredInstance(timezone="Mars/Olympus"))
    zone = effective.instance.timezone
    assert (zone.value, zone.source) == ("server", "default")
    assert effective.zone is None
    assert "Mars/Olympus" in caplog.text


# Vault preferences.


def _vault_prefs(
    settings: Settings, name: str, stored: StoredVault | None = None
) -> VaultPreferences:
    snapshot = build_effective_settings(
        settings,
        StoredSettings(vaults={1: stored or StoredVault()}),
        {name: 1},
    )
    return snapshot.for_name(name)


def _facts(field: EffectiveField[Any]) -> tuple[object, str, str | None, object]:
    return (field.value, field.source, field.env_var, field.shadowed)


def test_the_main_vault_follows_env_then_stored_then_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = _vault_prefs(settings_with(monkeypatch), "default")
    assert _facts(plain.templates_folder) == ("templates", "default", None, None)
    stored = _vault_prefs(
        settings_with(monkeypatch), "default", StoredVault(templates_folder="tpl")
    )
    assert _facts(stored.templates_folder) == ("tpl", "stored", None, None)
    locked = _vault_prefs(
        settings_with(monkeypatch, CEREBRUM_LINK_FORMAT="wikilink"),
        "default",
        StoredVault(link_format="markdown"),
    )
    assert _facts(locked.link_format) == (
        "wikilink",
        "env",
        "CEREBRUM_LINK_FORMAT",
        "markdown",
    )


def test_a_legacy_vite_folder_locks_naming_its_own_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefs = _vault_prefs(
        settings_with(monkeypatch, VITE_DAILY_NOTE_FOLDER="jr"),
        "default",
        StoredVault(daily_note_folder="stored"),
    )
    assert _facts(prefs.daily_note_folder) == (
        "jr",
        "env",
        "VITE_DAILY_NOTE_FOLDER",
        "stored",
    )


def test_a_vault_entry_locks_only_the_keys_it_sets_and_only_for_that_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch, _work(templates_folder="blueprints"))
    work = _vault_prefs(
        settings,
        "work",
        StoredVault(templates_folder="mine", daily_note_folder="log"),
    )
    assert _facts(work.templates_folder) == (
        "blueprints",
        "env",
        "CEREBRUM_VAULTS",
        "mine",
    )
    # The key the entry leaves out stays editable.
    assert _facts(work.daily_note_folder) == ("log", "stored", None, None)
    # The main vault is not locked by its neighbour's entry.
    main = _vault_prefs(settings, "default")
    assert main.templates_folder.source == "default"


def test_a_vault_inherits_the_main_vaults_server_setting_or_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inherits = _vault_prefs(
        settings_with(monkeypatch, _work(), CEREBRUM_TEMPLATES_FOLDER="shared-tpl"),
        "work",
    )
    assert _facts(inherits.templates_folder) == (
        "shared-tpl",
        "inherited",
        "CEREBRUM_TEMPLATES_FOLDER",
        None,
    )
    # Main sets nothing: its default, not an inheritance.
    bare = _vault_prefs(settings_with(monkeypatch, _work()), "work")
    assert _facts(bare.templates_folder) == ("templates", "default", None, None)


def test_a_vaults_own_stored_value_beats_the_inherited_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefs = _vault_prefs(
        settings_with(monkeypatch, _work(), CEREBRUM_LINK_FORMAT="wikilink"),
        "work",
        StoredVault(link_format="markdown"),
    )
    assert _facts(prefs.link_format) == ("markdown", "stored", None, None)


def test_the_main_vaults_stored_value_never_reaches_another_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch, _work())
    snapshot = build_effective_settings(
        settings,
        StoredSettings(
            vaults={
                1: StoredVault(templates_folder="main-only", link_format="wikilink")
            }
        ),
        {"default": 1, "work": 2},
    )
    assert snapshot.for_name("default").templates_folder.value == "main-only"
    work = snapshot.for_name("work")
    assert (work.templates_folder.value, work.templates_folder.source) == (
        "templates",
        "default",
    )
    assert work.link_format.value == "markdown"


def test_the_home_note_is_never_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = settings_with(
        monkeypatch,
        [*_work(), {"name": "own", "path": "/own", "home_note": "start"}],
        CEREBRUM_HOME_NOTE="index",
    )
    snapshot = build_effective_settings(
        settings, StoredSettings(), {"default": 1, "work": 2, "own": 3}
    )
    assert snapshot.for_name("default").home_note.value == "index.md"
    work = snapshot.for_name("work").home_note
    assert (work.value, work.source) == ("", "default")
    own = snapshot.for_name("own").home_note
    assert (own.value, own.source, own.env_var) == (
        "start.md",
        "env",
        "CEREBRUM_VAULTS",
    )


def test_a_vault_created_in_the_app_resolves_like_one_without_an_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch, CEREBRUM_LINK_FORMAT="wikilink")
    snapshot = build_effective_settings(
        settings,
        StoredSettings(vaults={5: StoredVault(home_note="hello")}),
        {"default": 1, "made": 5},
    )
    made = snapshot.for_name("made")
    assert _facts(made.link_format) == (
        "wikilink",
        "inherited",
        "CEREBRUM_LINK_FORMAT",
        None,
    )
    assert _facts(made.home_note) == ("hello.md", "stored", None, None)


def test_an_id_the_snapshot_lacks_resolves_through_the_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = build_effective_settings(
        settings_with(monkeypatch, CEREBRUM_TEMPLATES_FOLDER="shared"), None, {}
    )
    ghost = snapshot.for_vault(9999, "ghost")
    assert _facts(ghost.templates_folder)[:2] == ("shared", "inherited")
    assert _facts(ghost.home_note)[:2] == ("", "default")
    assert snapshot.for_name("also-unknown").link_format.value == "markdown"
    main = snapshot.for_vault(8888, "default")
    assert _facts(main.templates_folder)[:2] == ("shared", "env")


def test_a_stored_value_that_breaks_the_folder_rules_is_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="cerebrum.settings_store"):
        prefs = _vault_prefs(
            settings_with(monkeypatch),
            "default",
            StoredVault(
                daily_note_folder="../up",
                templates_folder=".hidden",
                home_note="/../x",
                link_format="html",
            ),
        )
    assert prefs.daily_note_folder.source == "default"
    assert prefs.templates_folder.source == "default"
    assert prefs.home_note.source == "default"
    assert prefs.link_format.source == "default"
    assert "ignoring a stored vault preference" in caplog.text


# Reading costs no query.


def test_reading_the_settings_runs_no_query(client: TestClient) -> None:
    state = cast(FastAPI, client.app).state
    vaults = [runtime.conn for runtime in state.vaults.values()]
    connections = [raw(state.auth_db), *vaults]
    statements: list[str] = []
    for conn in connections:
        conn.set_trace_callback(statements.append)
    try:
        snapshot = current_settings()
        assert snapshot.instance.activity_log.value is False
        assert snapshot.activity_retention_days is None
        snapshot.vault_date(datetime.now(UTC))
        assert snapshot.for_name("default").link_format.value == "markdown"
        assert snapshot.for_vault(123, "unknown").home_note.value == ""
    finally:
        for conn in connections:
            conn.set_trace_callback(None)
    assert not statements
