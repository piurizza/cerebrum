"""The periodic removal of old deleted notes, over every served vault."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cerebrum.main import create_app
from cerebrum.notes import trash
from cerebrum.settings import Settings, get_settings
from cerebrum.trash_purge import purge_every_vault
from tests.mcp_test_support import set_test_app_env

_OLD = ".trash/20200101T000000Z/a.md"


def _old_note(root: Path) -> Path:
    file = root / _OLD
    file.parent.mkdir(parents=True)
    file.write_text("old", encoding="utf-8")
    return file


def test_old_deleted_notes_are_removed_at_startup(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _old_note(vault)
    set_test_app_env(vault, monkeypatch)

    with TestClient(create_app()):
        for _ in range(100):
            if not old.exists():
                break
            time.sleep(0.05)

    assert not old.exists()


def test_a_pass_skips_vaults_it_may_not_write_and_survives_a_failure(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_test_app_env(vault, monkeypatch)
    get_settings.cache_clear()
    vaults: dict[str, Any] = {}
    files: dict[str, Path] = {}
    for name in ("read-only", "down", "fails", "fine"):
        root = tmp_path / name
        files[name] = _old_note(root)
        config = SimpleNamespace(root=root, name=name, read_only=name == "read-only")
        vaults[name] = SimpleNamespace(config=config, available=name != "down")
    vaults["missing"] = SimpleNamespace(
        config=SimpleNamespace(root=tmp_path / "no", name="missing", read_only=False),
        available=True,
    )
    remove = trash.shutil.rmtree

    def rmtree(folder: Path) -> None:
        if "fails" in str(folder):
            raise PermissionError("not yours")
        remove(folder)

    monkeypatch.setattr(trash.shutil, "rmtree", rmtree)
    app = SimpleNamespace(state=SimpleNamespace(vaults=vaults))

    purge_every_vault(cast(FastAPI, app))

    left = {name for name, file in files.items() if file.exists()}
    assert left == {"read-only", "down", "fails"}


def test_the_retention_is_30_days_unless_set(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_test_app_env(vault, monkeypatch)

    def days(raw: str) -> int:
        monkeypatch.setenv("CEREBRUM_TRASH_RETENTION_DAYS", raw)
        return Settings().cerebrum_trash_retention_days

    assert [days(raw) for raw in ("", "  ", "0", "7")] == [30, 30, 0, 7]
    for refused in ("-1", "forever", "99999999"):
        with pytest.raises(ValidationError):
            days(refused)
