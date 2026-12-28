"""One of several server processes does the background work (`duties.py`)."""

# pylint: disable=protected-access

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2 as httpx
import pytest

from cerebrum import serve
from cerebrum.index.db import connect
from cerebrum.notes import file_lock
from cerebrum.settings import Settings
from tests.postgres_support import connect_accounts
from tests.server_processes import servers


@pytest.fixture(name="lock_file")
def _lock_file(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path / "notes.lock"
    file_lock.unshare()


def _until(is_so: Callable[[], object]) -> None:
    deadline = time.monotonic() + 30
    while not is_so():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _signed_in(client: httpx.Client) -> None:
    account = {"username": "admin", "password": "correct horse battery"}
    client.post("/api/auth/register", json={**account, "token": "y" * 32})
    token = client.post("/api/auth/login", json=account).json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"


def _finds(client: httpx.Client, word: str) -> bool:
    return bool(client.get(f"/api/search?q={word}").json())


def test_another_process_takes_over_from_one_that_is_killed(
    tmp_path: Path, vault: Path
) -> None:
    connect_accounts()
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_PROCESSES": "3",
        "WATCHER_DEBOUNCE_MS": "50",
    }
    log = tmp_path / "server-0.log"
    with servers(tmp_path, 1, **env) as [client]:
        _until(lambda: log.read_text().count("Application startup complete") == 3)
        _signed_in(client)
        # Asked often enough for each process to answer.
        for _ in range(12):
            status = client.get("/api/status").json()
            assert status["vaults"][0]["watching"], status
        (vault / "one.md").write_text("alpaca")
        _until(lambda: _finds(client, "alpaca"))
        first = _with_duties(vault)[0]
        os.kill(first, signal.SIGKILL)
        _until(lambda: _with_duties(vault) not in ([], [first]))
        (vault / "two.md").write_text("buffalo")
        _until(lambda: _finds(client, "buffalo"))
        for word in ("alpaca", "buffalo") * 6:
            assert _finds(client, word)


def _with_duties(vault: Path) -> list[int]:
    """The processes with the thread that builds word indexes."""
    found = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if str(vault).encode() not in (process / "environ").read_bytes():
                continue
            threads = [
                (thread / "comm").read_text() for thread in process.glob("task/*")
            ]
        except OSError:
            continue
        if any(name.startswith("cerebrum-words") for name in threads):
            found.append(int(process.name))
    return found


def test_a_flag_is_seen_by_others_until_it_is_lowered(lock_file: Path) -> None:
    assert file_lock.share(lock_file)
    other = file_lock._Opened(lock_file)
    byte = file_lock._byte_of("flag x")
    assert not file_lock.is_flagged("x")
    assert file_lock.raise_flag("x")
    assert file_lock.is_flagged("x")
    assert other.is_locked_elsewhere(byte)
    assert not other.try_lock(byte)
    file_lock.lower_flag("x")
    assert not file_lock.is_flagged("x")
    assert other.try_lock(byte)
    assert file_lock.is_flagged("x")
    assert not file_lock.raise_flag("x")


def test_flags_work_without_other_processes() -> None:
    assert file_lock.raise_flag("y")
    assert file_lock.is_flagged("y")
    file_lock.lower_flag("y")
    assert not file_lock.is_flagged("y")


def test_an_index_knows_that_another_process_wrote(tmp_path: Path) -> None:
    here, there = connect(tmp_path / "x.db"), connect(tmp_path / "x.db")
    here.changed_elsewhere()
    assert not here.changed_elsewhere()
    with here.writing() as conn:
        conn.execute("PRAGMA user_version = 41")
    assert not here.changed_elsewhere()
    with there.writing() as conn:
        conn.execute("PRAGMA user_version = 42")
    assert here.changed_elsewhere()
    assert not here.changed_elsewhere()
    here.close()
    there.close()


def test_how_many_processes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vault: Path
) -> None:
    def number(cores: int, gigabytes: float, **said: int) -> int:
        sizes = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": int(gigabytes * 1e9 / 4096)}
        monkeypatch.setattr(os, "sched_getaffinity", lambda _: set(range(cores)))
        monkeypatch.setattr(os, "sysconf", sizes.__getitem__)
        settings = Settings(
            cerebrum_vault_path=vault,
            cerebrum_auth_db_path=tmp_path / "auth.sqlite3",
            **said,  # type: ignore[arg-type]
        )
        return serve.processes(settings)

    assert number(64, 256) == 4
    assert number(2, 256) == 2
    assert number(4, 1) == 1
    assert number(4, 0.4) == 1
    assert number(1, 1, cerebrum_processes=6) == 6
    monkeypatch.setattr(file_lock, "share", lambda _: False)
    assert number(8, 16) == 1


@pytest.mark.parametrize("number", ["1", "2"])
def test_a_server_that_cannot_start_ends_with_an_error(
    vault: Path, number: str
) -> None:
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_DATABASE_URL": "postgresql://no@such@place",
        "CEREBRUM_PROCESSES": number,
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    ended = subprocess.run(
        [sys.executable, "-m", "cerebrum.serve", "--port", "0"],
        env={**os.environ, **env},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert ended.returncode == 3, ended.stderr
    assert b"CEREBRUM_DATABASE_URL is not" in ended.stderr
