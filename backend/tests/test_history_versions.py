"""Reading a note's versions back, and restoring one."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from cerebrum.api.trash import purge_note
from cerebrum.history import recorder, worker
from cerebrum.history.journal import Change
from cerebrum.history.recorder import VaultHistory, change
from cerebrum.history.repository import HistoryError, Repository
from cerebrum.history.versions import Versions
from cerebrum.notes.service import move_note, write_note
from cerebrum.notes.trash import discard_note
from tests.mcp_test_support import issue_test_access_token, mcp_test_client

DAY = 86_400


def _seen(history: VaultHistory, path: str) -> list[str]:
    """Each version, the newest first: who, what, where."""
    return [
        " ".join(
            filter(
                None,
                (
                    version.account or version.channel,
                    version.action,
                    version.path,
                    version.moved_from and f"from {version.moved_from}",
                    version.moved_to and f"to {version.moved_to}",
                ),
            )
        )
        for version in history.versions(path, None, 100)
    ]


def _text(history: VaultHistory, path: str, number: int) -> str:
    version = history.versions(path, None, 100)[number]
    content = history.text(version.id, version.path)
    assert content is not None
    return content.decode().split("---\n")[-1].strip()


def _save(vault: Path, account: str, path: str, text: str) -> None:
    with change(vault, "edit", account, "web"):
        write_note(vault, path, text)


def _move(vault: Path, account: str, old: str, new: str) -> None:
    with change(vault, "move", account, "web"):
        move_note(vault, old, new)


def test_a_history_follows_the_note_and_not_its_path(
    vault: Path, history: VaultHistory
) -> None:
    _save(vault, "1", "a.md", "one")
    _save(vault, "1", "linker.md", "[x](a.md)")
    _move(vault, "2", "a.md", "b.md")
    _save(vault, "3", "a.md", "another note")
    _save(vault, "1", "b.md", "two")

    assert _seen(history, "b.md") == [
        "1 edit b.md",
        "2 move b.md from a.md",
        "1 create a.md",
    ]
    assert _seen(history, "a.md") == ["3 create a.md"]
    assert _seen(history, "linker.md") == ["2 relink linker.md", "1 create linker.md"]
    assert _text(history, "b.md", 2) == "one"

    _move(vault, "2", "b.md", "c.md")
    assert _seen(history, "b.md") == ["2 move b.md to c.md"]
    assert _seen(history, "c.md")[:2] == ["2 move c.md from b.md", "1 edit b.md"]
    assert _seen(history, "never.md") == []


def test_a_note_moved_back_and_a_new_title(vault: Path, history: VaultHistory) -> None:
    _save(vault, "1", "a.md", "one")
    _move(vault, "1", "a.md", "b.md")
    _move(vault, "1", "b.md", "a.md")
    with change(vault, "move", "2", "web"):
        move_note(vault, "a.md", "a.md", title="New")

    assert _seen(history, "a.md") == [
        "2 edit a.md",
        "1 move a.md from b.md",
        "1 move b.md from a.md",
        "1 create a.md",
    ]


def test_odd_names_are_read_back(vault: Path, history: VaultHistory) -> None:
    names = ["-a \"b\" 'c'.md", "commit x.md", ":(top)é.md", "sub/[a]*?.md"]
    for name in names:
        _save(vault, "1", name, f"text of {name}")

    for name in names:
        assert _seen(history, name) == [f"1 create {name}"]
        assert _text(history, name, 0) == f"text of {name}"


def test_what_is_left_after_the_cutoff_keeps_its_author(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_700_000_000
    saves = [
        (now - 9 * DAY, "1", "a.md", "one"),
        (now - 8 * DAY, "2", "a.md", "two"),
        (now - 7 * DAY, "3", "b.md", "other"),
        (now, "4", "a.md", "three"),
    ]
    for at, account, path, text in saves:
        monkeypatch.setattr(recorder.time, "time", lambda at=at: at)
        _save(vault, account, path, text)
        history.commit()
    dropped = history.versions("a.md", None, 10)[-1]
    assert history.forget_before(now - DAY)

    assert _seen(history, "a.md") == ["4 edit a.md", "2 edit a.md"]
    assert history.versions("a.md", None, 10)[1].at == now - 8 * DAY
    assert _text(history, "a.md", 1) == "two"
    assert _seen(history, "b.md") == ["3 create b.md"]
    assert history.text(dropped.id, dropped.path) is None

    # Twice, and with a note that was deleted in between.
    monkeypatch.setattr(recorder.time, "time", lambda: now + 5 * DAY)
    discard_note(vault, "b.md", retention_days=30)
    history.commit()
    assert history.forget_before(now + 6 * DAY)
    assert _seen(history, "a.md") == ["4 edit a.md"]
    assert _text(history, "a.md", 0) == "three"
    assert _seen(history, "b.md") == []


def test_an_index_damaged_inside_is_made_again(
    vault: Path, history: VaultHistory
) -> None:
    index = history.folder / "versions.sqlite3"

    def damage() -> None:
        recorder.detach(vault)
        size = index.stat().st_size
        with index.open("r+b") as file:
            file.seek(4096)
            file.write(b"x" * (size - 4096))
        recorder.attach(vault, history.folder)

    _save(vault, "1", "a.md", "one")
    history.commit()
    damage()
    by_reader = recorder.history_of(vault)
    assert by_reader is not None
    assert _seen(by_reader, "a.md") == ["1 create a.md"]
    damage()
    by_round = recorder.history_of(vault)
    assert by_round is not None
    _save(vault, "1", "a.md", "two")
    by_round.commit()
    by_round.commit()
    assert _seen(by_round, "a.md") == ["1 edit a.md", "1 create a.md"]


def test_links_updated_apart_from_their_move(
    vault: Path, history: VaultHistory
) -> None:
    write_note(vault, "linker.md", "old link")
    write_note(vault, "a.md", "one")
    this = Change("move-1", "move", "web", "1")
    other = Change("edit-1", "edit", "web", "2")
    history.record(this, [("a.md", None), ("b.md", b"one")])
    history.record(other, [("linker.md", b"theirs")])
    history.record(this, [("linker.md", b"new link")])

    assert _seen(history, "linker.md")[:2] == ["1 relink linker.md", "2 edit linker.md"]
    assert _seen(history, "b.md")[0] == "1 move b.md from a.md"


@pytest.mark.parametrize("cut", [False, True])
def test_a_lost_or_damaged_index_is_made_again(
    vault: Path, history: VaultHistory, cut: bool
) -> None:
    for text in ("one", "two"):
        _save(vault, "1", "a.md", text)
    _move(vault, "1", "a.md", "b.md")
    _save(vault, "2", "c.md", "other")
    history.commit()
    if cut:
        history.forget_before(int(time.time()) + DAY)
    recorder.detach(vault)
    index = history.folder / "versions.sqlite3"
    index.write_bytes(b"damaged" * 1000)
    recorder.attach(vault, history.folder)
    again = recorder.history_of(vault)
    assert again is not None

    # Who wrote a note before the first commit left is not in the repository.
    assert _seen(again, "b.md") == (
        ["outside start b.md"]
        if cut
        else ["1 move b.md from a.md", "1 edit a.md", "1 create a.md"]
    )
    assert _text(again, "b.md", 0) == "two"


def test_the_index_is_only_brought_up_to_date(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(vault, "1", "a.md", "one")
    history.commit()
    real_log = Repository.log
    asked = []

    def log(self: Repository, after: str | None) -> object:
        asked.append(after)
        return real_log(self, after)

    monkeypatch.setattr(Repository, "log", log)
    _save(vault, "1", "a.md", "two")
    history.commit()
    history.commit()
    assert len(asked) == 1 and asked[0] is not None

    # Another repository in its place: nothing of the old one is kept.
    other = Repository(history.folder / "other.git")
    versions = Versions(history.folder / "versions.sqlite3")
    versions.follow(other)
    assert len(versions.of_note("a.md", None, 10)) == 2
    versions.close()
    with pytest.raises(HistoryError):
        versions.of_note("a.md", None, 10)


def test_a_reader_does_not_wait_for_a_long_round(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "CATCH_UP_SECONDS", 0.01)
    _save(vault, "1", "a.md", "one")
    history.commit()
    _save(vault, "1", "a.md", "two")
    with history._writing:  # pylint: disable=protected-access
        assert len(history.versions("a.md", None, 10)) == 1
    assert len(history.versions("a.md", None, 10)) == 2


Ask = Callable[..., httpx.Response]


@pytest.fixture
def ask(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Ask]]:
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    # Only what a reader asks for is committed.
    monkeypatch.setattr(worker, "COMMIT_INTERVAL_SECONDS", 3600)
    with mcp_test_client(vault, monkeypatch) as client:
        auth = {"Authorization": f"Bearer {issue_test_access_token(client)}"}

        def request(method: str, path: str, **sent: Any) -> httpx.Response:
            headers = {**auth, **sent.pop("headers", {})}
            return client.request(method, f"/api/{path}", headers=headers, **sent)

        yield client, request


def test_an_old_version_is_restored_after_the_trash_was_purged(
    vault: Path, ask: tuple[TestClient, Ask]
) -> None:
    _, request = ask
    request("PUT", "notes/sub/a.md", content="first text")
    request("PUT", "notes/sub/a.md", content="second text")
    request("DELETE", "notes/sub/a.md")
    trashed = request("GET", "trash").json()["notes"][0]["path"]
    purge_note(vault, trashed)

    listed = request("GET", "notes/sub/a.md/history").json()
    assert listed["next_cursor"] is None
    assert [v["action"] for v in listed["versions"]] == ["delete", "edit", "create"]
    assert [v["deleted"] for v in listed["versions"]] == [True, False, False]
    first = listed["versions"][-1]
    assert (first["username"], first["user_id"]) == ("mcp-test-user", 1)
    assert first["channel"] == "web"
    assert first["at"].endswith("Z")

    text = request("GET", f"notes/{first['path']}/history/{first['id']}").json()
    assert text["content"].endswith("first text\n")
    restored = request(
        "POST",
        "notes/sub/a.md/history/restore",
        json={"id": first["id"], "base_version": None},
    )
    assert restored.status_code == 200, restored.text
    assert request("GET", "notes/sub/a.md").json()["content"].endswith("first text\n")
    assert request("GET", "search?q=first").json()
    newest = request("GET", "notes/sub/a.md/history").json()["versions"][0]
    assert (newest["action"], newest["username"]) == ("restore", "mcp-test-user")


def test_a_restore_checks_the_note_as_it_is_now(ask: tuple[TestClient, Ask]) -> None:
    _, request = ask
    request("PUT", "notes/a.md", content="one")
    old = request("PUT", "notes/a.md", content="two").json()["version"]
    now = request("PUT", "notes/a.md", content="three").json()["version"]
    request("POST", "notes/a.md/move", json={"new_path": "b.md"})
    now = request("GET", "notes/b.md").json()["version"]
    first = request("GET", "notes/b.md/history").json()["versions"][-1]

    def restore(**body: object) -> httpx.Response:
        sent = {"id": first["id"], "path": first["path"], "base_version": now, **body}
        return request("POST", "notes/b.md/history/restore", json=sent)

    assert restore(base_version=old).status_code == 412
    assert restore(base_version=None).status_code == 412
    assert restore(path=None).status_code == 404
    assert restore(id="0" * 40).status_code == 404
    assert restore(id="main").status_code == 422
    assert (
        request(
            "POST", "notes/b.md/history/restore", json={"id": first["id"]}
        ).status_code
        == 422
    )
    assert request("GET", "notes/b.md").json()["version"] == now
    assert restore().status_code == 200
    assert request("GET", "notes/b.md").json()["content"].endswith("one\n")


def test_a_long_history_comes_in_pages(ask: tuple[TestClient, Ask]) -> None:
    _, request = ask
    for number in range(3):
        request("PUT", "notes/a.md", content=f"text {number}")
    request("POST", "notes/a.md/move", json={"new_path": "b.md"})
    request("PUT", "notes/b.md", content="last")
    whole = request("GET", "notes/b.md/history").json()["versions"]
    assert len(whole) == 5

    for size in (1, 2, 3):
        paged: list[object] = []
        cursor: str | None = None
        for _ in range(10):
            asked = {"limit": size} | ({"cursor": cursor} if cursor else {})
            page = request("GET", "notes/b.md/history", params=asked).json()
            paged += page["versions"]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert paged == whole
    for wrong in ("x", "0:a.md", f"{'9' * 30}:a.md"):
        answer = request("GET", "notes/b.md/history", params={"cursor": wrong})
        assert answer.status_code == 422


@pytest.mark.parametrize("name", ["the blob 3 .md", "the blob story.md", "a\nb.md"])
def test_a_version_without_the_note_is_not_found(
    ask: tuple[TestClient, Ask], name: str
) -> None:
    _, request = ask
    request("PUT", "notes/a.md", content="one")
    first = request("GET", "notes/a.md/history").json()["versions"][0]["id"]
    path = quote(name)
    assert request("GET", f"notes/{path}/history/{first}").status_code == 404
    body = {"id": first, "path": name, "base_version": None}
    restored = request("POST", "notes/new.md/history/restore", json=body)
    assert restored.status_code == 404


@pytest.mark.parametrize("kept", [True, False])
def test_a_folder_named_history_is_one_like_any_other(
    vault: Path, ask: tuple[TestClient, Ask], kept: bool
) -> None:
    _, request = ask
    if not kept:
        recorder.detach(vault)
    for path in ("history/a.md", "x/history/a.md", "x/history/restore.md"):
        request("PUT", f"notes/{path}", content=path)
        assert path in request("GET", f"notes/{path}").json()["content"]
        assert request("GET", f"notes/{path}/backlinks").status_code == 200
        assert request("DELETE", f"notes/{path}").status_code == 204


def test_who_may_read_a_history(
    vault: Path, ask: tuple[TestClient, Ask], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, request = ask
    request("PUT", "notes/a.md", content="one")
    first = request("GET", "notes/a.md/history").json()["versions"][0]
    for path in ("../x.md", ".cerebrum/x.md", "a.txt", "a%00.md"):
        assert request("GET", f"notes/{path}/history").status_code in (400, 404)

    def failing(*_args: object) -> None:
        raise HistoryError("damaged")

    with monkeypatch.context() as patched:
        patched.setattr(Repository, "read", failing)
        answer = request("GET", f"notes/a.md/history/{first['id']}")
        assert answer.status_code == 503

    with monkeypatch.context() as patched:
        patched.setattr("cerebrum.api.history.at_least", lambda *_: False)
        for path in ("history", f"history/{first['id']}"):
            assert request("GET", f"notes/a.md/{path}").status_code == 403

    recorder.detach(vault)
    answer = request("GET", "notes/a.md/history")
    assert answer.status_code == 404
    assert "No history" in answer.json()["detail"]


def test_notes_gone_from_the_trash_are_listed(
    vault: Path, ask: tuple[TestClient, Ask]
) -> None:
    _, request = ask
    for name in ("purged", "trashed", "back", "moved", "by-hand"):
        request("PUT", f"notes/{name}.md", content=f"text of {name}")
    request("POST", "notes/moved.md/move", json={"new_path": "new.md"})
    request("DELETE", "notes/purged.md")
    trashed = request("GET", "trash").json()["notes"][0]["path"]
    request("DELETE", f"trash/{trashed}")
    request("DELETE", "notes/trashed.md")
    request("DELETE", "notes/back.md")
    request("PUT", "notes/back.md", content="again")
    (vault / "by-hand.md").unlink()
    found = recorder.history_of(vault)
    assert found is not None
    worker.Scan().run(found)

    listed = request("GET", "deleted-notes?limit=1").json()
    assert listed["total"] == 2
    assert [(n["path"], n["username"]) for n in listed["notes"]] == [
        ("by-hand.md", None)
    ]
    purged = request("GET", "deleted-notes").json()["notes"][1]
    assert (purged["path"], purged["username"]) == ("purged.md", "mcp-test-user")
    body = {"id": purged["version"], "base_version": None}
    restored = request("POST", "notes/purged.md/history/restore", json=body)
    assert "text of purged" in restored.json()["content"]
    assert request("GET", "deleted-notes").json()["total"] == 1
    assert request("GET", "vaults").json()[0]["history"] is True


def _changes(history: VaultHistory, cursor: str, limit: int) -> list[str]:
    """Every change after `cursor`, read `limit` at a time."""
    seen: list[str] = []
    while True:
        found = history.after(cursor, limit)
        assert found is not None
        page, cursor, more = found
        assert len(page) <= limit
        seen += [f"{v.action} {v.path}" for v in page]
        if not more:
            assert history.after(cursor, limit) == ([], cursor, False)
            return seen


def test_changes_come_once_and_in_order(vault: Path, history: VaultHistory) -> None:
    beginning = history.now()
    _save(vault, "1", "a.md", "[l](b.md) one")
    _save(vault, "1", "b.md", "two")
    middle = history.now()
    _move(vault, "2", "b.md", "c.md")
    discard_note(vault, "a.md", retention_days=30)

    later = ["relink a.md", "move b.md", "move c.md", "delete a.md"]
    for limit in (1, 2, 3, 100):
        assert _changes(history, middle, limit) == later
        assert _changes(history, beginning, limit) == [
            "create a.md",
            "create b.md",
            *later,
        ]


def test_a_cursor_survives_what_the_history_does_to_itself(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1_700_000_000
    monkeypatch.setattr(recorder.time, "time", lambda: now - 9 * DAY)
    beginning = history.now()
    _save(vault, "1", "a.md", "one")
    old = history.now()
    monkeypatch.setattr(recorder.time, "time", lambda: now - 8 * DAY)
    _save(vault, "1", "b.md", "text")
    _move(vault, "1", "b.md", "c.md")
    done = history.now()
    halfway = history.after(old, 2)
    assert halfway is not None
    assert halfway[2]
    monkeypatch.setattr(recorder.time, "time", lambda: now)
    _save(vault, "1", "a.md", "two")
    history.commit()
    assert history.forget_before(now - DAY)

    # The move it stopped in is the first commit now, without the old path, so
    # the rest of it can't be told.
    assert history.after(halfway[1], 10) is None
    assert _changes(history, done, 1) == ["edit a.md"]
    assert history.after(old, 10) is None
    assert history.after(beginning, 10) is None

    recorder.detach(vault)
    (history.folder / "versions.sqlite3").unlink()
    recorder.attach(vault, history.folder)
    again = recorder.history_of(vault)
    assert again is not None
    # That commit now lists every note there was.
    assert _changes(again, done, 1) == ["edit a.md"]
    assert again.after(beginning, 10) is None


def test_the_feed_tells_readers_what_and_writers_who(
    ask: tuple[TestClient, Ask], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, request = ask
    request("PUT", "notes/a.md", content="one")
    started = request("GET", "changes").json()
    assert (started["changes"], started["more"]) == ([], False)
    request("PUT", "notes/a.md", content="two")

    url = f"changes?after={started['cursor']}"
    (change,) = request("GET", url).json()["changes"]
    assert (change["path"], change["action"]) == ("a.md", "edit")
    assert (change["user_id"], change["username"]) == (1, "mcp-test-user")
    assert "content" not in change
    # A cursor names a note only in the middle of a commit.
    assert ":" not in request("GET", url).json()["cursor"]
    monkeypatch.setattr("cerebrum.api.history.at_least", lambda *_: False)
    (change,) = request("GET", url).json()["changes"]
    assert (change["user_id"], change["username"]) == (None, None)

    # Not what was there before the reader came.
    assert request("GET", f"changes?after={'0' * 40}").status_code == 410
    assert request("GET", f"changes?after={'a' * 40}").status_code == 410
    for wrong in ("x", "a" * 40 + ":", "a" * 40 + ":abc"):
        assert request("GET", f"changes?after={wrong}").status_code == 422


def test_a_good_cursor_is_not_refused_while_the_index_is_made(
    vault: Path, history: VaultHistory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(vault, "1", "a.md", "one")
    cursor = history.now()
    recorder.detach(vault)
    (history.folder / "versions.sqlite3").unlink()
    recorder.attach(vault, history.folder)
    again = recorder.history_of(vault)
    assert again is not None
    monkeypatch.setattr(again, "_catch_up", lambda: None)
    for ask_it in (again.now, lambda: again.after(cursor, 10)):
        with pytest.raises(HistoryError):
            ask_it()
    monkeypatch.undo()
    assert again.after(cursor, 10) == ([], cursor, False)
