"""The configuration docs page lists every user-facing environment variable
exactly once, and nothing else. Variables come from the backend `Settings`,
every `.env.example` (commented examples included), the Compose file, the
options the install script documents, and the `import.meta.env.VITE_*`
values the web and desktop apps read. Its "Docker `.env`" column must match
what `docker-compose.yml` actually passes through."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from cerebrum.settings import Settings
from tests.settings_support import APP_EDITABLE_VARIABLES

_ROOT = Path(__file__).parents[2]
_PAGE = _ROOT / "website" / "docs" / "reference" / "configuration.md"
_ENV_EXAMPLES = [
    _ROOT / ".env.example",
    _ROOT / "backend" / ".env.example",
    _ROOT / "frontend" / ".env.example",
    _ROOT / "desktop" / ".env.example",
]
# Hooks the installer's own tests use; not options for people.
_TEST_HOOKS = {"CEREBRUM_COMPOSE_SOURCE", "CEREBRUM_SKIP_PULL"}

_ENV_KEY = re.compile(r"^#?\s*([A-Z][A-Z0-9_]*)=", re.MULTILINE)
_COMPOSE_VAR = re.compile(r"\$\{([A-Z][A-Z0-9_]*)")
# The install script's header lists its options as `#   NAME  description`.
_INSTALL_OPTION = re.compile(r"^#\s{2,}(CEREBRUM_[A-Z_]+)\b", re.MULTILINE)
# `| `NAME` | default | yes/no | description |`
_TABLE_ROW = re.compile(
    r"^\| `([A-Z][A-Z0-9_]*)` \| [^|]* \| (yes|no) \|", re.MULTILINE
)
_VITE_READ = re.compile(r"import\.meta\.env\.(VITE_[A-Z0-9_]+)")
_APP_SOURCES = [_ROOT / "frontend" / "src", _ROOT / "desktop" / "src"]


def _compose_variables() -> set[str]:
    compose = (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    return set(_COMPOSE_VAR.findall(compose))


def _sources() -> set[str]:
    # pylint can't infer pydantic's class-level `model_fields` mapping.
    names = {f.upper() for f in Settings.model_fields}  # pylint: disable=not-an-iterable
    for example in _ENV_EXAMPLES:
        names |= set(_ENV_KEY.findall(example.read_text(encoding="utf-8")))
    names |= _compose_variables()
    install = (_ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    names |= set(_INSTALL_OPTION.findall(install))
    for source_dir in _APP_SOURCES:
        for source in source_dir.rglob("*.ts*"):
            names |= set(_VITE_READ.findall(source.read_text(encoding="utf-8")))
    return names - _TEST_HOOKS


def _rows() -> list[tuple[str, str]]:
    return _TABLE_ROW.findall(_PAGE.read_text(encoding="utf-8"))


def _documented() -> list[str]:
    return [name for name, _ in _rows()]


def test_every_variable_has_a_row() -> None:
    missing = sorted(_sources() - set(_documented()))
    assert not missing, f"add these to {_PAGE.relative_to(_ROOT)}: {missing}"


def test_no_row_for_a_variable_nothing_defines() -> None:
    stale = sorted(set(_documented()) - _sources())
    assert not stale, f"remove these from {_PAGE.relative_to(_ROOT)}: {stale}"


def test_each_variable_has_one_row() -> None:
    rows = _documented()
    duplicates = sorted({name for name in rows if rows.count(name) > 1})
    assert not duplicates, f"listed more than once: {duplicates}"


def test_sources_include_variables_outside_settings() -> None:
    sources = _sources()
    assert {
        "CEREBRUM_PORT",
        "VITE_DAILY_NOTE_FOLDER",
        "WATCHFILES_FORCE_POLLING",
        "CEREBRUM_INSTALL_DIR",
    } <= sources
    assert not _TEST_HOOKS & sources


def test_docker_column_matches_the_compose_file() -> None:
    compose = _compose_variables()
    wrong = sorted(
        name for name, docker in _rows() if (docker == "yes") != (name in compose)
    )
    assert not wrong, f"fix the Docker `.env` column for: {wrong}"


# `${NAME:-default}` with a plain default (no nested `${...}` fallback).
_COMPOSE_DEFAULT = re.compile(r"\$\{([A-Z][A-Z0-9_]*):-([^}$]*)\}")


def _as_env_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def test_compose_defaults_match_the_backend() -> None:
    # Compose hands the container its default when `.env` leaves a variable
    # out, so a default that differs from the backend's own would quietly
    # change behaviour for Docker installs only.
    compose = (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    fields = Settings.model_fields
    wrong = [
        f"{name}: compose {default!r}, backend {_as_env_text(field.default)!r}"
        for name, default in _COMPOSE_DEFAULT.findall(compose)
        if default
        and (field := fields.get(name.lower())) is not None
        and default != _as_env_text(field.default)
    ]
    assert not wrong, wrong


# The settings an admin can also change in the app: compose must hand them
# to the backend blank when `.env` leaves them out, or a default would count
# as set on the server and lock the field for everyone.
def test_compose_passes_every_app_editable_setting_through_blank() -> None:
    compose = (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    wrong = [
        name
        for name in APP_EDITABLE_VARIABLES
        if not re.search(
            rf"^\s+{name}: \$\{{{name}:-\}}\s*$", compose, flags=re.MULTILINE
        )
    ]
    assert not wrong, f"pass these through as ${{NAME:-}}, with no default: {wrong}"


def test_the_installer_unsets_every_app_editable_variable_and_the_vaults_list() -> None:
    # Compose prefers a shell variable over `.env`, so one left in the shell
    # would lock a field in the app that `.env` does not set.
    install = (_ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
    block = re.search(r"^\s*unset (?:[^\n]*\\\n)*[^\n]*$", install, flags=re.MULTILINE)
    assert block is not None, "install.sh has no `unset` block"
    unset = set(re.findall(r"[A-Z][A-Z0-9_]+", block.group(0)))
    missing = sorted({*APP_EDITABLE_VARIABLES, "CEREBRUM_VAULTS"} - unset)
    assert not missing, f"add these to the `unset` list in install.sh: {missing}"


def test_env_example_leaves_the_app_editable_settings_commented_out() -> None:
    # Copied as it is, the file must leave these editable in the app.
    text = (_ROOT / ".env.example").read_text(encoding="utf-8")
    set_lines = [
        line
        for line in text.splitlines()
        if (match := re.match(r"([A-Z][A-Z0-9_]*)=(.*)$", line))
        and match.group(1) in APP_EDITABLE_VARIABLES
        and match.group(2).strip()
    ]
    assert not set_lines, set_lines
    for name in (
        "CEREBRUM_DAILY_NOTE_FOLDER",
        "CEREBRUM_TEMPLATES_FOLDER",
        "CEREBRUM_LINK_FORMAT",
        "CEREBRUM_HOME_NOTE",
    ):
        assert re.search(rf"^# {name}=", text, flags=re.MULTILINE), name


def test_the_server_starts_with_what_compose_passes_for_unset_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose = (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    passed = re.findall(r"^ +([A-Z_]+): \$\{\w+:-([^{}]*)\}$", compose, re.MULTILINE)
    assert ("CEREBRUM_PROCESSES", "") in passed
    for name, default in passed:
        monkeypatch.setenv(name, default)
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    assert Settings().cerebrum_processes is None
