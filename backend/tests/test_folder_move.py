"""`POST /api/folders/move`."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from cerebrum.index import indexer
from cerebrum.index.db import list_notes
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import (
    PendingRenameCache,
    apply_watch_batch,
    rebuild_index,
)
from cerebrum.index.own_moves import noted_in
from cerebrum.notes import service
from cerebrum.notes.folder_move import check_folder_move, move_folder
from cerebrum.notes.service import (
    InvalidNotePathError,
    move_note,
    retarget_note_links,
    write_note,
)
from tests.mcp_test_support import issue_test_access_token, mcp_test_client

_NOTES = {
    "old/a.md": "[b](b.md) [c](sub/c.md) [out](../out.md) [[b]]\n",
    "old/b.md": "![x](b.attachments/x.png)\n",
    "old/sub/c.md": "[a](../a.md) [out](../../out.md)\n",
    "out.md": "[a](old/a.md) [[old/b]]\n",
    "older/z.md": "stays\n",
}


def _fill(vault: Path, client: TestClient) -> None:
    for path, text in _NOTES.items():
        assert client.put(f"/api/notes/{path}", content=text).status_code < 300
    (vault / "old/b.attachments").mkdir()
    (vault / "old/b.attachments/x.png").write_bytes(b"png")
    (vault / "old/data.csv").write_text("1")
    (vault / "old/link.csv").symlink_to("data.csv")
    (vault / "old/empty").mkdir()


def _move(
    client: TestClient, folder: str, new_folder: str, **more: bool
) -> tuple[int, object]:
    body = {"folder": folder, "new_folder": new_folder, **more}
    answer = client.post("/api/folders/move", json=body)
    return answer.status_code, answer.json()


def _body(vault: Path, path: str) -> str:
    return (vault / path).read_text().rsplit("---\n", 1)[-1].strip()


def test_a_folder_moves_with_everything(
    authenticated_client: TestClient, vault: Path
) -> None:
    _fill(vault, authenticated_client)
    answer = _move(authenticated_client, "old/", "new/place")
    assert answer == (200, {"folder": "new/place", "moved": 3, "failed": []})
    assert not (vault / "old").exists()
    assert _body(vault, "new/place/a.md") == (
        "[b](b.md) [c](sub/c.md) [out](../../out.md) [[b]]"
    )
    assert _body(vault, "new/place/sub/c.md") == "[a](../a.md) [out](../../../out.md)"
    assert _body(vault, "out.md") == "[a](new/place/a.md) [[b]]"
    assert (vault / "new/place/b.attachments/x.png").read_bytes() == b"png"
    assert (vault / "new/place/data.csv").read_text() == "1"
    assert (vault / "new/place/link.csv").is_symlink()
    assert _body(vault, "older/z.md") == "stays"
    listed = {note["path"] for note in authenticated_client.get("/api/notes").json()}
    assert listed == {
        "new/place/a.md",
        "new/place/b.md",
        "new/place/sub/c.md",
        "older/z.md",
        "out.md",
    }


@pytest.mark.parametrize(
    ("folder", "new_folder", "status"),
    [
        ("none", "x", 404),
        ("old", "older", 409),
        ("old", "out.md", 409),
        ("old", "old/in", 400),
        ("old", "old", 400),
        ("old", ".trash/x", 400),
        ("old", "../x", 400),
        ("old", " / ", 400),
        ("", "x", 400),
        ("old", "x\\y", 400),
        ("old", "n.attachments", 400),
        ("old", "x" * 300, 400),
    ],
)
def test_what_is_refused_changes_nothing(
    authenticated_client: TestClient,
    vault: Path,
    folder: str,
    new_folder: str,
    status: int,
) -> None:
    _fill(vault, authenticated_client)
    before = sorted(vault.rglob("*"))
    assert _move(authenticated_client, folder, new_folder)[0] == status
    assert sorted(vault.rglob("*")) == before


def test_a_note_that_cant_be_read_stays(
    authenticated_client: TestClient, vault: Path
) -> None:
    _fill(vault, authenticated_client)
    (vault / "old/b.md").write_bytes(b"---\na: [\n---\n")
    _, answer = _move(authenticated_client, "old", "new")
    assert answer == {"folder": "new", "moved": 2, "failed": ["old/b.md"]}
    assert (vault / "old/b.attachments/x.png").is_file()
    assert (vault / "new/data.csv").is_file()


def test_the_watcher_leaves_the_links_of_a_move_made_here(
    vault: Path, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_note(vault, "a.md", "[b](b.md)")
    write_note(vault, "b.md", "text")
    rebuild_index(db, vault)
    seen: list[str] = []
    monkeypatch.setattr(
        indexer, "retarget_note_links", lambda *move: seen.append(move[1])
    )
    # The index still has the old path: the move isn't over.
    move_note(vault, "b.md", "sub/b.md", note_the_move=noted_in(db))
    apply_watch_batch(db, vault, {"b.md", "sub/b.md"}, PendingRenameCache(30))
    assert not seen
    assert {note.path for note in list_notes(db)} == {"a.md", "sub/b.md"}
    # One made by another program is relinked.
    (vault / "sub/b.md").rename(vault / "c.md")
    apply_watch_batch(db, vault, {"sub/b.md", "c.md"}, PendingRenameCache(30))
    assert seen == ["sub/b.md"]
    # Undone and done again by another program: that isn't ours either.
    (vault / "c.md").rename(vault / "b.md")
    move_note(vault, "b.md", "sub/b.md", note_the_move=noted_in(db))
    rebuild_index(db, vault)
    for old, new in [("sub/b.md", "b.md"), ("b.md", "sub/b.md")]:
        (vault / old).rename(vault / new)
        apply_watch_batch(db, vault, {old, new}, PendingRenameCache(30))
    assert seen == ["sub/b.md", "sub/b.md", "b.md"]


def test_each_note_keeps_its_history(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CEREBRUM_HISTORY", "true")
    with mcp_test_client(vault, monkeypatch) as client:
        token = issue_test_access_token(client)
        client.headers["Authorization"] = f"Bearer {token}"
        _fill(vault, client)
        assert _move(client, "old", "new")[0] == 200
        for name in ("a.md", "b.md", "sub/c.md"):
            found = client.get(f"/api/notes/new/{name}/history").json()["versions"]
            # Links are rewritten after the move, which is a version of its own.
            assert f"old/{name}" in [version["moved_from"] for version in found]
            assert found[-1]["action"] == "create"
        assert client.get("/api/deleted-notes").json()["total"] == 0


def test_into_a_folder_that_is_there(
    authenticated_client: TestClient, vault: Path
) -> None:
    _fill(vault, authenticated_client)
    answer = _move(authenticated_client, "old", "older", into_existing=True)
    assert answer == (200, {"folder": "older", "moved": 3, "failed": []})
    assert (vault / "older/data.csv").is_file() and (vault / "older/z.md").is_file()
    # One note in the way stops all.
    write_note(vault, "more/z.md", "z")
    write_note(vault, "more/y.md", "y")
    status, body = _move(authenticated_client, "more", "older", into_existing=True)
    assert (status, body["detail"]) == (409, "older/z.md is there already")  # type: ignore[index]
    assert (vault / "more/y.md").is_file()


def test_a_note_that_is_a_link_moves_as_a_link(
    authenticated_client: TestClient, vault: Path
) -> None:
    _fill(vault, authenticated_client)
    (vault / "old/sub/alias.md").symlink_to("../../out.md")
    (vault / "old/inner.md").symlink_to("a.md")
    assert _move(authenticated_client, "old", "x/new")[0] == 200
    assert (vault / "out.md").is_file() and not (vault / "out.md").is_symlink()
    assert (vault / "x/new/sub/alias.md").resolve() == (vault / "out.md").resolve()
    assert (vault / "x/new/inner.md").readlink() == Path("a.md")
    assert not (vault / "old").exists()
    # A folder that is a link would move what is somewhere else.
    (vault / "linked").symlink_to("x")
    assert _move(authenticated_client, "linked/new", "y")[0] in (400, 404)


def test_links_that_failed_get_another_try(
    authenticated_client: TestClient, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill(vault, authenticated_client)
    rebase = service._rebase_own_links  # pylint: disable=protected-access
    failed: list[tuple[str, str]] = []

    def fail_once(root: Path, body: str, moved: tuple[str, str], *more: object) -> str:
        if moved[0] == "old/a.md" and not failed:
            failed.append(moved)
            raise OSError("disk")
        return rebase(root, body, moved, *more)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "_rebase_own_links", fail_once)
    answer = _move(authenticated_client, "old", "new/place")
    assert answer == (200, {"folder": "new/place", "moved": 3, "failed": []})
    assert "[out](../../out.md)" in _body(vault, "new/place/a.md")
    assert "new/place/a.md" in _body(vault, "out.md")


def test_a_name_that_ends_in_a_space(
    authenticated_client: TestClient, vault: Path
) -> None:
    (vault / "odd ").mkdir()
    write_note(vault, "odd /a.md", "a")
    assert _move(authenticated_client, "odd ", " odd ")[0] == 200
    assert (vault / "odd/a.md").is_file()


def test_a_note_on_its_way_elsewhere_keeps_its_files(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("n", "stays"):
        write_note(vault, f"old/{name}.md", "![x](n.attachments/x.png)\n")
    (vault / "old/n.attachments").mkdir()
    (vault / "old/n.attachments/x.png").write_bytes(b"png")
    halfway, go_on = Event(), Event()
    move_files = service.move_attachment_dir

    def wait_halfway(root: Path, path: str, new_path: str) -> None:
        if new_path == "else/n.md":
            halfway.set()
            go_on.wait(1)
        move_files(root, path, new_path)

    monkeypatch.setattr(service, "move_attachment_dir", wait_halfway)
    with ThreadPoolExecutor(1) as pool:
        moving = pool.submit(move_note, vault, "old/n.md", "else/n.md")
        assert halfway.wait(5)
        notes = check_folder_move(vault, "old", "new")
        list(move_folder(vault, ("old", "new"), notes, lambda *_: []))
        go_on.set()
        moving.result()
    assert (vault / "else/n.attachments/x.png").read_bytes() == b"png"
    assert (vault / "new/stays.md").exists()
    assert not (vault / "old").exists()


def test_a_move_never_replaces_a_file_left_at_its_new_place(vault: Path) -> None:
    write_note(vault, "a.md", "![x](a.attachments/x.png)\n")
    for folder, data in (("a.attachments", b"mine"), ("b.attachments", b"other")):
        (vault / folder).mkdir()
        (vault / folder / "x.png").write_bytes(data)
    with pytest.raises(InvalidNotePathError) as refused:
        move_note(vault, "a.md", "b.md")
    assert "another file named x.png" in (refused.value.reason or "")
    assert (vault / "a.md").exists()
    assert (vault / "b.attachments/x.png").read_bytes() == b"other"
    # Nor one made outside Cerebrum, which can't be refused.
    (vault / "a.md").rename(vault / "b.md")
    retarget_note_links(vault, "a.md", "b.md")
    assert (vault / "a.attachments/x.png").read_bytes() == b"mine"
    assert (vault / "b.attachments/x.png").read_bytes() == b"other"
    assert "a.attachments/x.png" in (vault / "b.md").read_text()
    (vault / "b.md").rename(vault / "a.md")
    # The same file is not in the way.
    (vault / "b.attachments/x.png").write_bytes(b"mine")
    move_note(vault, "a.md", "b.md")
    assert not (vault / "a.attachments").exists()


def test_a_folder_of_attachments_leaves_those_of_a_note_that_stays(
    vault: Path,
) -> None:
    write_note(vault, "n.md", "![x](n.attachments/x.png)\n")
    write_note(vault, "n.attachments/inner.md", "inner\n")
    (vault / "n.attachments/x.png").write_bytes(b"png")
    notes = check_folder_move(vault, "n.attachments", "new")
    list(move_folder(vault, ("n.attachments", "new"), notes, lambda *_: []))
    assert (vault / "new/inner.md").exists()
    assert (vault / "n.attachments/x.png").exists()


@pytest.mark.parametrize("odd", [b"od\xffd.md", b"f\xff/d.md"])
def test_a_folder_with_a_name_that_is_not_utf_8_stays_whole(
    authenticated_client: TestClient, vault: Path, odd: bytes
) -> None:
    _fill(vault, authenticated_client)
    note = Path(os.fsdecode(os.fsencode(vault / "old") + b"/" + odd))
    note.parent.mkdir(exist_ok=True)
    note.touch()

    status, answer = _move(authenticated_client, "old", "new")

    assert status == 400
    assert "isn't UTF-8" in str(answer)
    assert (vault / "old/a.md").exists() and not (vault / "new").exists()
