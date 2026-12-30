"""An index file that something damaged is made again from the notes."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cerebrum.index.db import connect, search_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import rebuild_index
from tests import test_runtime_vaults as runtime_vaults
from tests.test_runtime_vaults import _wait_for

vaults_dir = runtime_vaults.vaults_dir
admin = runtime_vaults.admin


def _damage_the_words(index: IndexFile) -> None:
    with index.writing() as conn:
        conn.execute("UPDATE notes_fts_data SET block = x'00ff00ff' WHERE id > 10")


def test_a_file_that_is_no_index_is_made_again(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    file.write_bytes(b"not a database" * 1000)
    (tmp_path / "index.sqlite3-wal").write_bytes(b"old")

    index = connect(file)

    with index.reading() as conn:
        assert conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
    index.close()


def test_the_check_deletes_a_damaged_index_and_leaves_a_whole_one(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.md").write_text("alpaca")
    index = connect(tmp_path / "index.sqlite3")
    rebuild_index(index, tmp_path)
    index.check()
    assert index.is_there()

    _damage_the_words(index)
    index.check()

    assert not index.is_there()
    index.close()


def test_other_errors_delete_nothing(tmp_path: Path) -> None:
    index = connect(tmp_path / "index.sqlite3")
    with pytest.raises(sqlite3.OperationalError), index.reading() as conn:
        conn.execute("SELECT * FROM no_such_table")
    assert index.is_there()
    index.close()


def test_a_running_server_builds_a_damaged_index_again(admin: TestClient) -> None:
    assert admin.post("/api/vaults", json={"name": "alpha"}).status_code == 201
    vaults = cast(FastAPI, admin.app).state
    old = vaults.vaults["alpha"]
    _wait_for(lambda: vaults.vaults["alpha"].status == "ready")
    for number in range(30):
        note = f"/api/v/alpha/notes/{number}.md"
        assert admin.put(note, content=f"alpaca {number}").status_code < 300
    _damage_the_words(old.index)

    # The first search that meets the damage.
    with pytest.raises(sqlite3.DatabaseError):
        search_notes(old.index, "alpaca")

    _wait_for(lambda: vaults.vaults["alpha"] is not old)
    _wait_for(lambda: vaults.vaults["alpha"].status == "ready")
    found = admin.get("/api/v/alpha/search?q=alpaca").json()
    assert len(found) >= 20
