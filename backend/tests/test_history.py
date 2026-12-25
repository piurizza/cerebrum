from __future__ import annotations

import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import httpx2 as httpx
import pytest

from cerebrum.history import recorder, worker
from cerebrum.history.journal import Journal
from cerebrum.history.recorder import VaultHistory, change
from cerebrum.history.repository import HistoryError, Repository
from cerebrum.notes.service import (
    delete_note,
    move_note,
    write_note,
)
from cerebrum.notes.trash import discard_note, restore_note
from cerebrum.settings import Settings
from tests.mcp_test_support import issue_test_access_token, mcp_test_client
from tests.test_mcp_tools import _call, _mcp_server

DAY = 86_400


@pytest.fixture
def history(vault: Path, tmp_path: Path) -> Iterator[VaultHistory]:
    recorder.attach(vault, tmp_path / "state")
    found = recorder.history_of(vault)
    assert found is not None
    yield found
    recorder.detach(vault)


def _git(history: VaultHistory, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(history.folder / "notes.git"), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_COUNT": "1"}
        | {"GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"},
    ).stdout


def _log(history: VaultHistory, *args: str) -> list[str]:
    """The commits, the oldest first: who, through what, and what."""
    form = "%an %(trailers:key=Cerebrum-Channel,valueonly,separator=) %s"
    return _git(history, "log", "--reverse", f"--format={form}", *args).splitlines()


def _files(history: VaultHistory) -> list[str]:
    return _git(history, "ls-tree", "-r", "--name-only", "main").splitlines()


def test_each_save_is_a_commit_of_whoever_made_it(
    vault: Path, history: VaultHistory
) -> None:
    with change(vault, "edit", "7", "web"):
        write_note(vault, "a.md", "one")
    with change(vault, "edit", "8", "mcp"):
        first = write_note(vault, "a.md", "two").content
    with change(vault, "delete", "7", "api"):
        discard_note(vault, "a.md", retention_days=30)

    assert history.has_work
    assert history.commit() == 3
    assert not history.has_work
    assert _log(history) == [
        "7 web create a.md",
        "8 mcp edit a.md",
        "7 api delete a.md",
    ]
    assert _git(history, "show", "main~1:a.md") == first
    assert _files(history) == []


def test_a_delete_for_good_and_a_restore(vault: Path, history: VaultHistory) -> None:
    write_note(vault, "a.md", "one")
    trashed = discard_note(vault, "a.md", retention_days=30)
    assert trashed is not None
    with change(vault, "restore", "7", "web"):
        restore_note(vault, trashed)
    with change(vault, "delete", "7", "web"):
        delete_note(vault, "a.md")
    history.commit()

    assert _log(history)[2:] == ["7 web restore a.md", "7 web delete a.md"]


def test_a_move_is_one_commit_with_the_notes_it_relinks(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "old.md", "text")
    write_note(vault, "linker.md", "[x](old.md)")
    history.commit()

    with change(vault, "move", "7", "web"):
        move_note(vault, "old.md", "sub/new.md")
        # A round of commits in the middle of it leaves it whole.
        assert history.commit() == 0
    assert history.commit() == 1

    assert _log(history)[-1] == "7 web move sub/new.md and 2 more"
    assert _files(history) == ["linker.md", "sub/new.md"]
    assert "sub/new.md" in _git(history, "show", "main:linker.md")


def test_changes_that_overlap_keep_the_last_version(history: VaultHistory) -> None:
    long = recorder.outside("move")
    history.record(long, [("a.md", b"1")])
    history.record(recorder.outside("edit"), [("b.md", b"2")])
    history.record(long, [("b.md", b"3"), ("c.md", b"4")])

    assert history.commit() == 3
    assert _git(history, "show", "main:b.md") == "3"
    assert _git(history, "show", "main:c.md") == "4"


def test_a_version_from_another_program_is_kept_before_a_save_replaces_it(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "one")
    (vault / "a.md").write_text("typed elsewhere", encoding="utf-8")
    with change(vault, "edit", "7", "mcp"):
        write_note(vault, "a.md", "two")
    history.commit()

    assert _log(history)[1:] == ["outside outside edit a.md", "7 mcp edit a.md"]
    assert _git(history, "show", "main~1:a.md") == "typed elsewhere"


def test_the_scan_finds_what_other_programs_did(
    vault: Path, tmp_path: Path, history: VaultHistory
) -> None:
    scan = worker.Scan()
    (tmp_path / "private.md").write_text("no", encoding="utf-8")
    for name in ("a.md", "b.md", ".hidden/c.md", ".trash/d.md", 'odd "\\ è.md'):
        (vault / name).parent.mkdir(exist_ok=True)
        (vault / name).write_text(name, encoding="utf-8")
        os.utime(vault / name, (1, 1))
    (vault / "out.md").symlink_to(tmp_path / "private.md")
    (vault / "link.md").symlink_to(vault / "a.md")
    scan.run(history)
    assert history.commit() == 1
    assert set(history.repository.notes()) == {"a.md", "b.md", 'odd "\\ è.md'}

    scan.run(history)
    assert not history.has_work

    (vault / "a.md").write_text("new", encoding="utf-8")
    (vault / "b.md").unlink()
    scan.run(history)
    assert history.commit() == 1
    assert set(history.repository.notes()) == {"a.md", 'odd "\\ è.md'}


def test_a_folder_that_takes_the_name_of_a_note(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "one")
    delete_note(vault, "a.md")
    write_note(vault, "a.md/b.md", "two")
    history.record(
        recorder.outside("edit"), [("a.md", b"note again"), ("a.md/b.md", None)]
    )
    history.commit()

    assert _files(history) == ["a.md"]


def test_a_failure_of_git_loses_nothing(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(history.repository, "_git", "/no/such/program")
        write_note(vault, "a.md", "one")
        with pytest.raises(HistoryError):
            history.commit()
    write_note(vault, "a.md", "two")

    assert history.commit() == 2


def test_what_was_waiting_is_committed_once_after_a_restart(
    vault: Path, tmp_path: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "one")
    write_note(vault, "a.md", "two")
    # Stopped after the commits, before the journal was emptied.
    monkeypatch.setattr(Journal, "drop_through", None)
    with pytest.raises(TypeError):
        history.commit()
    monkeypatch.undo()
    write_note(vault, "b.md", "three")
    recorder.detach(vault)
    (history.folder / "notes.git" / "refs/heads/main.lock").touch()

    recorder.attach(vault, tmp_path / "state")
    again = recorder.history_of(vault)
    assert again is not None
    assert again.has_work
    assert again.commit() == 1
    assert len(_log(again)) == 3


def test_a_new_journal_is_not_mistaken_for_the_old_one(
    vault: Path, tmp_path: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "one")
    history.commit()
    recorder.detach(vault)
    for file in history.folder.glob("journal.sqlite3*"):
        file.unlink()

    recorder.attach(vault, tmp_path / "state")
    write_note(vault, "b.md", "two")
    recorder.detach(vault)
    recorder.attach(vault, tmp_path / "state")
    again = recorder.history_of(vault)
    assert again is not None
    assert again.commit() == 1


def test_versions_past_the_retention_are_gone(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder.time, "time", lambda: clock)
    clock = 1_700_000_000.0
    write_note(vault, "still.md", "never changed")
    for text in ("password", "clean", "newer"):
        clock += 10 * DAY
        write_note(vault, "a.md", text)
        history.commit()
    old = _git(history, "rev-parse", "main~2:a.md").strip()
    newest = _git(history, "rev-parse", "main")

    # The version in force at the cutoff stays.
    assert history.forget_before(int(clock) - 5 * DAY)
    assert not history.forget_before(int(clock) - 5 * DAY)
    assert len(_log(history)) == 2
    assert "clean" in _git(history, "show", "main~1:a.md")
    assert "never changed" in _git(history, "show", "main:still.md")
    assert _git(history, "rev-parse", "main") == newest
    with pytest.raises(subprocess.CalledProcessError):
        _git(history, "cat-file", "-e", old)

    write_note(vault, "a.md", "after")
    history.commit()
    assert history.forget_before(int(clock) + DAY)
    assert len(_log(history)) == 1
    _git(history, "fsck")


def test_a_save_under_a_wrong_clock_drops_no_recent_version(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_700_000_000.0
    monkeypatch.setattr(recorder.time, "time", lambda: clock)
    for clock in (now - 10 * DAY, now - 9 * DAY, 0.0, now):
        write_note(vault, "a.md", f"at {clock}")
        history.commit()

    assert not history.forget_before(int(now) - 365 * DAY)
    assert len(_log(history)) == 4


def test_a_clean_up_that_failed_is_finished_later(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "password")
    write_note(vault, "a.md", "clean")
    history.commit()
    old = _git(history, "rev-parse", "main~1:a.md").strip()
    real_run = Repository._run  # pylint: disable=protected-access
    later = int(recorder.time.time()) + DAY

    def run(self: Repository, *args: str, data: bytes | None = None) -> bytes:
        if args[0] == "gc":
            raise HistoryError("no space")
        return real_run(self, *args, data=data)

    with monkeypatch.context() as patched:
        patched.setattr(Repository, "_run", run)
        with pytest.raises(HistoryError):
            history.forget_before(later)
    _git(history, "cat-file", "-e", old)

    assert history.forget_before(later)
    with pytest.raises(subprocess.CalledProcessError):
        _git(history, "cat-file", "-e", old)
    assert not history.forget_before(later)


def test_committed_text_does_not_linger_in_the_journal(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "a.md", "password")
    history.commit()
    history.tidy()

    for file in history.folder.glob("journal.sqlite3*"):
        assert b"password" not in file.read_bytes()


def test_a_folder_or_a_link_in_the_place_of_a_note(
    vault: Path, history: VaultHistory
) -> None:
    for name in ("folder.md", "link.md", "real.md", "sub/in.md"):
        write_note(vault, name, name)
    for name in ("folder.md", "link.md"):
        (vault / name).unlink()
    (vault / "folder.md").mkdir()
    (vault / "link.md").symlink_to(vault / "real.md")
    (vault / "sub").rename(vault / "moved")
    (vault / "sub").symlink_to(vault / "moved")
    worker.Scan().run(history)
    history.commit()

    assert _files(history) == ["moved/in.md", "real.md"]


def test_a_round_that_fails_is_tried_again(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    rounds = worker.Rounds()
    write_note(vault, "a.md", "one")
    with monkeypatch.context() as patched:
        patched.setattr(VaultHistory, "forget_before", None)
        assert rounds.is_due(100, history)
        rounds.run(100, history)
    assert _files(history) == ["a.md"]
    assert not rounds.is_due(100 + worker.RETRY_SECONDS - 1, history)
    assert rounds.is_due(100 + worker.RETRY_SECONDS, history)

    rounds.run(200, history)
    assert not rounds.is_due(201, history)
    write_note(vault, "a.md", "two")
    assert rounds.is_due(201, history)


def test_without_git_the_notes_are_still_served(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    recorder.attach(vault, tmp_path / "state")

    assert recorder.history_of(vault) is None
    assert write_note(vault, "a.md", "one").path == "a.md"
    recorder.detach(vault)


def test_when_too_much_waits_the_saves_go_on(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "MOST_PENDING_BYTES", 10)
    write_note(vault, "a.md", "a long text")
    assert not history.has_work

    # The scan catches up once there is room.
    monkeypatch.setattr(recorder, "MOST_PENDING_BYTES", 10_000)
    worker.Scan().run(history)
    assert history.commit() == 1


def _settings(vault: Path, **values: object) -> Settings:
    return Settings(
        auth_jwt_secret="x" * 32,
        auth_setup_token="y" * 32,
        cerebrum_vault_path=vault,
        **values,  # type: ignore[arg-type]
    )


def test_which_vaults_have_a_history(vault: Path, tmp_path: Path) -> None:
    vaults = [
        {"name": "same", "path": tmp_path / "same"},
        {"name": "other", "path": tmp_path / "other", "history": False},
        {
            "name": "read",
            "path": tmp_path / "read",
            "read_only": True,
            "index_path": tmp_path / "read.sqlite3",
        },
    ]
    on = _settings(vault, cerebrum_history=True, cerebrum_vaults=vaults)
    assert [c.history for c in on.vault_configs()] == [True, True, False, False]
    vaults[1]["history"] = True
    off = _settings(vault, cerebrum_history="", cerebrum_vaults=vaults)
    assert [c.history for c in off.vault_configs()] == [False, False, True, False]
    assert _settings(vault, cerebrum_history_retention_days=" ") == _settings(vault)


def _serve(vault: Path, port: int, log: Path) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "CEREBRUM_VAULT_PATH": str(vault),
        "CEREBRUM_HISTORY": "true",
        "AUTH_JWT_SECRET": "x" * 32,
        "AUTH_SETUP_TOKEN": "y" * 32,
    }
    with log.open("ab") as out:
        server = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", "uvicorn", "cerebrum.main:app"]
            + ["--port", str(port)],
            env=env,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    for _ in range(300):
        try:
            httpx.get(f"http://127.0.0.1:{port}/api/health")
            return server
        except httpx.TransportError:
            time.sleep(0.1)
    server.kill()
    raise AssertionError(log.read_text())


def test_a_hard_kill_during_saves_loses_none_of_them(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}/api"
    saved = 0
    server = _serve(vault, port, tmp_path / "log")
    try:
        who = {"username": "ann", "password": "z" * 16}
        httpx.post(f"{base}/auth/register", json={**who, "token": "y" * 32})
        token = httpx.post(f"{base}/auth/login", json=who).json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}
        for _ in range(2):
            until = time.monotonic() + 2.5
            while time.monotonic() < until:
                answer = httpx.put(
                    f"{base}/notes/n.md", content=f"save {saved}.", headers=auth
                )
                assert answer.status_code == 200, answer.text
                saved += 1
            os.killpg(server.pid, signal.SIGKILL)
            server.wait()
            server = _serve(vault, port, tmp_path / "log")
        time.sleep(3)
    finally:
        os.killpg(server.pid, signal.SIGKILL)
        server.wait()

    recorder.attach(vault, vault / ".cerebrum" / "index.sqlite3-history")
    history = recorder.history_of(vault)
    assert history is not None
    history.commit()
    commits = _git(history, "log", "--reverse", "-p", "--format=", "main")
    texts = [line[1:] for line in commits.splitlines() if line.startswith("+save")]
    recorder.detach(vault)
    assert saved > 20
    assert texts == [f"save {n}." for n in range(saved)]
    assert {line.split()[0] for line in _log(history)} == {"1"}


@pytest.mark.usefixtures("mcp_caller")
def test_every_route_and_tool_says_who_did_it(  # pylint: disable=too-many-locals
    vault: Path, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    monkeypatch.setattr(worker, "COMMIT_INTERVAL_SECONDS", 3600)
    today = {"date": "2026-01-02"}
    with mcp_test_client(vault, monkeypatch) as client:
        history = recorder.history_of(vault)
        assert history is not None
        auth = {"Authorization": f"Bearer {issue_test_access_token(client)}"}

        def rest(method: str, path: str, **sent: object) -> dict[str, object]:
            answer = client.request(method, f"/api/{path}", headers=auth, **sent)
            assert answer.is_success, answer.text
            return cast(dict[str, object], answer.json()) if answer.content else {}

        def tool(name: str, **arguments: object) -> str:
            return str(_call(tools, name, arguments).content[0].text)

        rest("PUT", "notes/a.md", content="one")
        rest("PUT", "notes/a.md", content="two")
        rest("POST", "notes/a.md/move", json={"new_path": "b.md"})
        task = rest("POST", "tasks", json={"text": "water", **today})["task"]
        assert isinstance(task, dict)
        which = {key: task[key] for key in ("path", "line", "text")}
        rest("POST", "tasks/done", json={**which, "done": True, **today})
        rest("DELETE", "notes/b.md")
        trashed = rest("GET", "trash")["notes"]
        assert isinstance(trashed, list)
        rest("POST", "trash/restore", json={"path": trashed[0]["path"]})
        by_rest = history.commit()

        tools = _mcp_server(db)
        tool("create-note", path="c.md", content="one")
        tool("append-to-note", path="c.md", content="more")
        tool("edit-note", path="c.md", old_text="more", new_text="less")
        tool("update-note", path="c.md", content="two", base_version="*")
        tool("move-note", path="c.md", new_path="d.md")
        tool("add-task", text="feed", **today)
        tool("set-task-done", **which, done=False)
        gone = tool("delete-note", path="d.md").split("'")[3]
        tool("move-note", path=gone, new_path="d.md")
        history.commit()

        log = _log(history)
    assert recorder.history_of(vault) is None
    daily = which["path"]
    assert log[:by_rest] == [
        "1 web create a.md",
        "1 web edit a.md",
        "1 web move b.md and 1 more",
        f"1 web task-add {daily}",
        f"1 web task-done {daily}",
        "1 web delete b.md",
        "1 web restore b.md",
    ]
    assert log[by_rest:] == [
        "1 mcp create c.md",
        "1 mcp edit c.md",
        "1 mcp edit c.md",
        "1 mcp edit c.md",
        "1 mcp move d.md and 1 more",
        f"1 mcp task-add {daily}",
        f"1 mcp task-undone {daily}",
        "1 mcp delete d.md",
        "1 mcp restore d.md",
    ]
