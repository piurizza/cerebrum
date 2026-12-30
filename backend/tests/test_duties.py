"""One of several server processes does the background work (`duties.py`)."""

# pylint: disable=protected-access

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest

from cerebrum import serve
from cerebrum.index.db import connect
from cerebrum.index.indexer import PendingRenameCache
from cerebrum.notes import file_lock
from cerebrum.settings import Settings
from cerebrum.vaults import (
    VaultAccess,
    VaultFailedToStartError,
    VaultRuntime,
    check_writable,
    folder_id,
)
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
        # The connections to a process that is killed are reset.
        client.headers["Connection"] = "close"
        assert _finds(client, "alpaca")
        first = _with_duties(vault)[0]
        os.kill(first, signal.SIGKILL)
        _until(lambda: _with_duties(vault) not in ([], [first]))
        (vault / "two.md").write_text("buffalo")
        _until(lambda: _finds(client, "buffalo"))
        for word in ("alpaca", "buffalo") * 6:
            assert _finds(client, word)


def test_the_others_end_with_the_main_process(tmp_path: Path, vault: Path) -> None:
    connect_accounts()
    log = tmp_path / "log"
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_PROCESSES": "2",
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    with (
        log.open("w") as output,
        subprocess.Popen(
            [sys.executable, "-m", "cerebrum.serve", "--port", "0"],
            env={**os.environ, **env},
            stdout=output,
            stderr=output,
        ) as main,
    ):
        try:
            _until(lambda: log.read_text().count("Application startup complete") == 2)
        finally:
            main.kill()
        _until(lambda: log.read_text().count("Application shutdown complete") == 2)


def _with_duties(vault: Path) -> list[int]:
    """The processes of this server that watch a folder."""
    found = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if str(vault).encode() not in (process / "environ").read_bytes():
                continue
            # Not only opened: a change before the folder is added is missed.
            watches = any(
                "inotify wd:" in (process / "fdinfo" / file.name).read_text()
                for file in (process / "fd").iterdir()
                if os.readlink(file) == "anon_inode:inotify"
            )
        except OSError:
            continue
        if watches:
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


def test_a_container_s_limits_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sizes = {"SC_PAGE_SIZE": 4096, "SC_PHYS_PAGES": 16_000_000}
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: set(range(8)))
    monkeypatch.setattr(os, "sysconf", sizes.__getitem__)
    monkeypatch.setattr(serve, "_LIMITS", tmp_path)
    assert serve._fitting() == 4
    (tmp_path / "memory.max").write_text("max\n")
    (tmp_path / "cpu.max").write_text("max 100000\n")
    assert serve._fitting() == 4
    (tmp_path / "cpu.max").write_text("250000 100000\n")
    assert serve._fitting() == 2
    (tmp_path / "memory.max").write_text("536870912\n")
    assert serve._fitting() == 1


def _status(client: httpx.Client) -> dict[str, Any]:
    return dict(client.get("/api/status").json())


def _vault(client: httpx.Client, name: str) -> dict[str, Any]:
    return next(one for one in _status(client)["vaults"] if one["name"] == name)


@pytest.fixture(name="three")
def _three(tmp_path: Path, vault: Path) -> Iterator[httpx.Client]:
    """A server of three processes, with a vault whose folder isn't there and one
    whose index can't be built, and an embeddings endpoint that doesn't answer."""
    connect_accounts()
    team, late = tmp_path / "team", tmp_path / "late"
    team.mkdir()
    # Not a file, so that no index opens.
    (team / ".cerebrum" / "index.sqlite3").mkdir(parents=True)
    vaults = [
        {"name": "team", "path": str(team)},
        {"name": "late", "path": str(late)},
        {
            "name": "outside",
            "path": str(tmp_path / "outside"),
            "index_path": str(tmp_path / "outside.sqlite3"),
        },
    ]
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_VAULTS": json.dumps(vaults),
        "CEREBRUM_PROCESSES": "3",
        "WATCHER_DEBOUNCE_MS": "50",
        "CEREBRUM_EMBEDDINGS_URL": "http://127.0.0.1:9/v1/embeddings",
    }
    log = tmp_path / "server-0.log"
    with servers(tmp_path, 1, **env) as [client]:
        _until(lambda: log.read_text().count("Application startup complete") == 3)
        _signed_in(client)
        # So that each request may go to another process.
        client.headers["Connection"] = "close"
        yield client


def test_every_process_says_the_same_of_a_vault(
    three: httpx.Client, tmp_path: Path
) -> None:
    for _ in range(20):
        assert _vault(three, "late")["status"] == "unavailable"
        assert _vault(three, "team")["status"] == "unavailable"
        put = three.put("/api/v/team/notes/x.md", content="text")
        assert put.status_code == 503, put.text
    (tmp_path / "late").mkdir()
    (tmp_path / "late" / "one.md").write_text("alpaca")
    _until(lambda: _vault(three, "late")["status"] == "ready")
    time.sleep(2)
    for _ in range(20):
        assert _vault(three, "late")["status"] == "ready"
        assert three.get("/api/v/late/search?q=alpaca").json()
    # Watched like the others.
    (tmp_path / "late" / "two.md").write_text("buffalo")
    _until(lambda: three.get("/api/v/late/search?q=buffalo").json())
    # Deleted with its index, and made again.
    shutil.rmtree(tmp_path / "late")
    _until(lambda: _vault(three, "late")["status"] == "unavailable")
    (tmp_path / "late").mkdir()
    (tmp_path / "late" / "three.md").write_text("camel")
    _until(lambda: three.get("/api/v/late/search?q=camel").json())
    time.sleep(2)
    for _ in range(20):
        assert _vault(three, "late") == _vault(three, "late") | {
            "status": "ready",
            "notes": 1,
            "watching": True,
        }


def test_a_late_folder_with_its_index_outside_is_watched(
    three: httpx.Client, tmp_path: Path
) -> None:
    _until(lambda: _vault(three, "outside")["status"] == "unavailable")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "one.md").write_text("alpaca")
    _until(lambda: _vault(three, "outside")["watching"])
    (tmp_path / "outside" / "two.md").write_text("buffalo")
    _until(lambda: three.get("/api/v/outside/search?q=buffalo").json())
    # Another one in its place, which the watcher of the first doesn't see.
    (tmp_path / "outside").rename(tmp_path / "moved")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "three.md").write_text("camel")
    _until(lambda: three.get("/api/v/outside/search?q=camel").json())
    assert not three.get("/api/v/outside/search?q=buffalo").json()
    (tmp_path / "outside" / "four.md").write_text("dingo")
    _until(lambda: three.get("/api/v/outside/search?q=dingo").json())


@pytest.mark.skipif(not hasattr(os, "statx"), reason="Python before 3.15")
def test_a_folder_made_again_at_once_is_another(tmp_path: Path) -> None:
    folder = tmp_path / "notes"
    seen = set()
    for _ in range(5):
        folder.mkdir()
        seen.add(folder_id(folder))
        folder.rmdir()
        # The times of files move on every few milliseconds.
        time.sleep(0.02)
    assert len(seen) == 5
    assert not folder_id(folder)


def test_a_late_folder_is_read_without_a_watcher(tmp_path: Path, vault: Path) -> None:
    connect_accounts()
    late = {
        "name": "late",
        "path": str(tmp_path / "late"),
        "index_path": str(tmp_path / "late.sqlite3"),
    }
    env = {
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_VAULTS": json.dumps([late]),
        "WATCHER_ENABLED": "false",
    }
    with servers(tmp_path, 1, **env) as [client]:
        _signed_in(client)
        time.sleep(1)
        (tmp_path / "late").mkdir()
        (tmp_path / "late" / "one.md").write_text("alpaca")
        _until(lambda: client.get("/api/v/late/search?q=alpaca").json())


def test_every_process_knows_that_the_embeddings_are_down(
    three: httpx.Client,
) -> None:
    assert three.put("/api/notes/a.md", content="text").status_code == 200
    _until(lambda: _status(three)["embeddings"] == "down")
    time.sleep(2)
    for _ in range(20):
        assert _status(three)["embeddings"] == "down"


def test_a_vault_whose_index_another_process_could_not_build_refuses_writes(
    lock_file: Path, tmp_path: Path
) -> None:
    root = tmp_path / "team"
    root.mkdir()
    index = connect(tmp_path / "x.db")
    runtime = VaultRuntime(
        config=dataclasses.replace(
            Settings(cerebrum_vault_path=tmp_path).vault_configs()[0],
            name="team",
            root=root,
            is_default=False,
        ),
        index=index,
        pending_renames=PendingRenameCache(30),
        indexing=True,
    )
    access = VaultAccess(runtime=runtime, role="write")
    assert file_lock.share(lock_file)
    check_writable(access, "write")
    assert runtime.status == "indexing"
    other = file_lock._Opened(lock_file)
    assert other.try_lock(file_lock._byte_of(f"flag {runtime.failed_flag}"))
    assert runtime.status == "unavailable"
    assert "could not be opened or built" in str(runtime.unavailable_reason)
    with pytest.raises(VaultFailedToStartError):
        check_writable(access, "write")
    index.close()


# As in a container of Docker Desktop on a Mac, shortened.
_MAC_MOUNTS = r"""
600 500 0:60 / / rw,relatime master:1 - overlay overlay rw,lowerdir=/x
601 600 254:1 /docker/volumes/data/_data /data/cerebrum rw - ext4 /dev/vda1 rw
602 600 0:48 /me/my\040notes /data/my\040notes rw - fakeowner /run/host_mark/Users rw
603 602 254:1 /docker/volumes/index/_data /data/my\040notes/index rw - ext4 /dev/vda1 rw
604 600 254:1 /docker/volumes/v/_data /data/vaults rw - ext4 /dev/vda1 rw
605 604 0:49 /me/team /data/vaults/team rw - fakeowner /run/host_mark/Users rw
606 600 254:1 /docker/volumes/w/_data /data/others rw - ext4 /dev/vda1 rw
"""


@pytest.mark.parametrize(
    ("index", "said", "number"),
    [
        ("/data/cerebrum/index.sqlite3", {}, 4),
        ("/data/my notes/.cerebrum/index.sqlite3", {}, 1),
        ("/data/my notes/.cerebrum/index.sqlite3", {"cerebrum_processes": 4}, 1),
        ("/data/my notes/index/index.sqlite3", {}, 4),
        ("/data/cerebrum/i", {"cerebrum_vaults_dir": "/data/my notes/more"}, 1),
        ("/data/cerebrum/i", {"cerebrum_vaults_dir": "/data/vaults"}, 1),
        ("/data/cerebrum/i", {"cerebrum_vaults_dir": "/data/others"}, 4),
        ("/data/cerebrum/i", {"cerebrum_auth_db_path": "/data/my notes/a"}, 1),
    ],
)
def test_one_process_where_several_would_damage_the_index(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    index: str,
    said: dict[str, Any],
    number: int,
) -> None:
    mounts = tmp_path / "mountinfo"
    mounts.write_text(_MAC_MOUNTS.lstrip())
    monkeypatch.setattr(serve, "_MOUNTS", mounts)
    monkeypatch.setattr(serve, "_fitting", lambda: 4)
    monkeypatch.setattr(file_lock, "share", lambda _: True)
    paths = {"cerebrum_auth_db_path": "/data/cerebrum/auth", **said}
    settings = Settings(
        cerebrum_vault_path=Path("/data/my notes"),
        cerebrum_index_path=Path(index),
        **paths,
    )
    assert serve.processes(settings) == number


def test_a_system_that_does_not_name_its_disks_may_have_several(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(serve, "_MOUNTS", tmp_path / "none")
    assert serve._kind_of_disk(tmp_path, serve._disks()) is None
