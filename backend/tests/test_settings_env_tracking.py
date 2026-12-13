"""Which app-editable settings the environment sets (`Settings.env_var_for`):
"set" means non-blank, from the process environment, the `.env` file or a
constructor argument, so a compose `${VAR:-}` passthrough leaves a field
editable in the app (KTD4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cerebrum.settings import ExtraVault, Settings
from tests.settings_support import APP_EDITABLE_VARIABLES, settings_with

_FIELDS = tuple(
    name.lower() for name in APP_EDITABLE_VARIABLES if name.startswith("CEREBRUM_")
)


def test_blank_variables_leave_every_field_unset_with_its_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(monkeypatch)
    assert [settings.env_var_for(field) for field in _FIELDS] == [None] * len(_FIELDS)
    assert settings.cerebrum_daily_note_folder == "daily"
    assert settings.cerebrum_templates_folder == "templates"
    assert settings.cerebrum_link_format == "markdown"
    assert settings.cerebrum_home_note == ""
    # Blank bool and Literal values fall back to the default, not an error.
    assert settings.cerebrum_activity_log is False
    assert settings.cerebrum_activity_retention_days is None
    assert settings.cerebrum_timezone == ""


def test_whitespace_only_counts_as_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = settings_with(
        monkeypatch,
        CEREBRUM_LINK_FORMAT="  ",
        CEREBRUM_ACTIVITY_LOG=" ",
        CEREBRUM_TIMEZONE=" ",
    )
    assert settings.env_var_for("cerebrum_link_format") is None
    assert settings.env_var_for("cerebrum_activity_log") is None
    assert settings.env_var_for("cerebrum_timezone") is None


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("CEREBRUM_DAILY_NOTE_FOLDER", "journal"),
        ("CEREBRUM_TEMPLATES_FOLDER", "tpl"),
        ("CEREBRUM_LINK_FORMAT", "wikilink"),
        ("CEREBRUM_HOME_NOTE", "index.md"),
        ("CEREBRUM_ACTIVITY_LOG", "true"),
        # An explicit `false` is still the operator's word.
        ("CEREBRUM_ACTIVITY_LOG", "false"),
        ("CEREBRUM_ACTIVITY_RETENTION_DAYS", "30"),
        ("CEREBRUM_TIMEZONE", "Europe/Rome"),
    ],
)
def test_a_non_blank_variable_sets_its_field_and_only_that_one(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    settings = settings_with(monkeypatch, **{variable: value})
    assert {
        field: settings.env_var_for(field)
        for field in _FIELDS
        if settings.env_var_for(field)
    } == {variable.lower(): variable}


def test_a_legacy_vite_folder_sets_the_field_and_is_named_as_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(
        monkeypatch,
        VITE_DAILY_NOTE_FOLDER="/old-daily/",
        VITE_TEMPLATES_FOLDER="old-tpl",
    )
    assert settings.cerebrum_daily_note_folder == "old-daily"
    assert settings.cerebrum_templates_folder == "old-tpl"
    assert (
        settings.env_var_for("cerebrum_daily_note_folder") == "VITE_DAILY_NOTE_FOLDER"
    )
    assert settings.env_var_for("cerebrum_templates_folder") == (
        "VITE_TEMPLATES_FOLDER"
    )


def test_the_cerebrum_variable_outranks_its_legacy_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(
        monkeypatch,
        CEREBRUM_DAILY_NOTE_FOLDER="journal",
        VITE_DAILY_NOTE_FOLDER="old-daily",
    )
    assert settings.cerebrum_daily_note_folder == "journal"
    assert settings.env_var_for("cerebrum_daily_note_folder") == (
        "CEREBRUM_DAILY_NOTE_FOLDER"
    )


def test_a_value_only_in_an_env_file_counts_as_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in APP_EDITABLE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CEREBRUM_LINK_FORMAT=wikilink\n"
        "CEREBRUM_TIMEZONE=\n"
        "VITE_TEMPLATES_FOLDER=old-tpl\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.cerebrum_link_format == "wikilink"
    assert settings.env_var_for("cerebrum_link_format") == "CEREBRUM_LINK_FORMAT"
    assert settings.env_var_for("cerebrum_templates_folder") == "VITE_TEMPLATES_FOLDER"
    # A blank line in the file is not a value.
    assert settings.env_var_for("cerebrum_timezone") is None


def test_a_constructor_argument_counts_as_set() -> None:
    settings = Settings(cerebrum_activity_log=False)  # type: ignore[call-arg]
    assert settings.env_var_for("cerebrum_activity_log") == "CEREBRUM_ACTIVITY_LOG"
    assert settings.env_var_for("cerebrum_link_format") is None


def test_a_vault_entry_keeps_an_absent_key_as_not_set() -> None:
    entry = ExtraVault(
        name="work",
        path=Path("/work"),
        templates_folder="tpl",
        daily_note_folder="  ",
        link_format="",
    )
    assert entry.templates_folder == "tpl"
    # Absent and blank both mean "not set here": they lock nothing.
    assert entry.daily_note_folder is None
    assert entry.link_format is None
    assert entry.home_note is None


def test_vault_configs_still_fill_a_vault_from_the_servers_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_with(
        monkeypatch,
        [{"name": "work", "path": "/work", "templates_folder": "tpl"}],
        CEREBRUM_LINK_FORMAT="wikilink",
    )
    _, work = settings.vault_configs()
    assert (work.templates_folder, work.link_format, work.daily_note_folder) == (
        "tpl",
        "wikilink",
        "daily",
    )
