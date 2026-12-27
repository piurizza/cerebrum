from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from cerebrum.api import notes as notes_api


def test_put_then_get_note(authenticated_client: TestClient) -> None:
    put_response = authenticated_client.put(
        "/api/notes/a.md", content="---\ntitle: A\n---\nBody.\n"
    )
    assert put_response.status_code == 200
    assert put_response.json()["title"] == "A"

    get_response = authenticated_client.get("/api/notes/a.md")
    assert get_response.status_code == 200
    assert get_response.json()["title"] == "A"


def test_list_notes_includes_written_note(authenticated_client: TestClient) -> None:
    authenticated_client.put("/api/notes/a.md", content="content")

    response = authenticated_client.get("/api/notes")

    assert response.status_code == 200
    assert [note["path"] for note in response.json()] == ["a.md"]


def test_delete_note_then_get_returns_404(authenticated_client: TestClient) -> None:
    authenticated_client.put("/api/notes/a.md", content="content")

    delete_response = authenticated_client.delete("/api/notes/a.md")
    assert delete_response.status_code == 204

    get_response = authenticated_client.get("/api/notes/a.md")
    assert get_response.status_code == 404


def test_get_missing_note_returns_404(authenticated_client: TestClient) -> None:
    response = authenticated_client.get("/api/notes/missing.md")

    assert response.status_code == 404


def test_put_invalid_suffix_returns_400(authenticated_client: TestClient) -> None:
    response = authenticated_client.put("/api/notes/note.txt", content="content")

    assert response.status_code == 400


def test_put_malformed_frontmatter_returns_400_not_500(
    authenticated_client: TestClient,
) -> None:
    # Regression: typing directly into the frontmatter block used to crash
    # this endpoint with an unhandled 500 instead of a clean 400.
    response = authenticated_client.put(
        "/api/notes/a.md",
        content="---\ntags: []Hello from the create-note test.\ntitle: a\n---\nBody.\n",
    )

    assert response.status_code == 400


def test_move_note_relocates_and_updates_index(
    authenticated_client: TestClient,
) -> None:
    authenticated_client.put("/api/notes/a.md", content="---\ntitle: A\n---\nBody.\n")

    move_response = authenticated_client.post(
        "/api/notes/a.md/move", json={"new_path": "folder/b.md"}
    )
    assert move_response.status_code == 200
    assert move_response.json()["path"] == "folder/b.md"

    assert authenticated_client.get("/api/notes/a.md").status_code == 404
    assert authenticated_client.get("/api/notes/folder/b.md").status_code == 200

    list_response = authenticated_client.get("/api/notes")
    assert [note["path"] for note in list_response.json()] == ["folder/b.md"]


def test_move_note_takes_any_spelling_of_its_paths(
    authenticated_client: TestClient,
) -> None:
    authenticated_client.put("/api/notes/a.md", content="x")
    authenticated_client.put("/api/notes/b.md", content="[A](a.md)")

    moved = authenticated_client.post(
        "/api/notes/a.md/move", json={"new_path": "./sub//a.md"}
    )

    assert moved.json()["path"] == "sub/a.md"
    listed = authenticated_client.get("/api/notes").json()
    assert sorted(note["path"] for note in listed) == ["b.md", "sub/a.md"]


def test_move_note_missing_source_returns_404(authenticated_client: TestClient) -> None:
    response = authenticated_client.post(
        "/api/notes/missing.md/move", json={"new_path": "target.md"}
    )

    assert response.status_code == 404


def test_move_note_existing_destination_returns_409(
    authenticated_client: TestClient,
) -> None:
    authenticated_client.put("/api/notes/a.md", content="content")
    authenticated_client.put("/api/notes/b.md", content="content")

    response = authenticated_client.post(
        "/api/notes/a.md/move", json={"new_path": "b.md"}
    )

    assert response.status_code == 409


def test_move_note_retargets_other_notes_incoming_links(
    authenticated_client: TestClient,
) -> None:
    # Moving a note rewrites other notes' link text so it keeps pointing
    # at the moved note -- not just the file on disk, but the index too
    # (backlinks/graph must reflect the new path, not a broken old one).
    authenticated_client.put("/api/notes/a.md", content="See [B](b.md).")
    authenticated_client.put("/api/notes/b.md", content="content")

    authenticated_client.post("/api/notes/b.md/move", json={"new_path": "folder/b.md"})

    assert (
        "[B](folder/b.md)"
        in authenticated_client.get("/api/notes/a.md").json()["content"]
    )

    backlinks_old_path = authenticated_client.get("/api/notes/b.md/backlinks")
    assert backlinks_old_path.json() == []

    backlinks_new_path = authenticated_client.get("/api/notes/folder/b.md/backlinks")
    assert [note["path"] for note in backlinks_new_path.json()] == ["a.md"]

    graph = authenticated_client.get("/api/graph").json()
    nodes_by_path = {node["path"]: node for node in graph["nodes"]}
    assert "b.md" not in nodes_by_path  # no longer a ghost node either
    assert nodes_by_path["folder/b.md"]["exists"] is True


def test_a_deleted_note_leaves_the_list_and_its_restore_brings_it_back(
    authenticated_client: TestClient, vault: Path
) -> None:
    authenticated_client.put("/api/notes/a.md", content="See [x](d/x.md)")
    authenticated_client.put("/api/notes/d/x.md", content="content")
    text = (vault / "d/x.md").read_bytes()

    def listed() -> list[str]:
        return [note["path"] for note in authenticated_client.get("/api/notes").json()]

    # An odd spelling is the same note, for the index too.
    deleted = authenticated_client.delete("/api/notes/d//x.md")

    assert deleted.status_code == 204
    assert listed() == ["a.md"]
    trash = authenticated_client.get("/api/trash").json()
    assert (trash["total"], trash["retention_days"]) == (1, 30)
    [item] = trash["notes"]
    assert item["original_path"] == "d/x.md"
    # Still readable, so that one can look before restoring it.
    assert authenticated_client.get(f"/api/notes/{item['path']}").status_code == 200
    assert authenticated_client.delete(f"/api/notes/{item['path']}").status_code == 400

    where = {"path": item["path"]}
    restored = authenticated_client.post("/api/trash/restore", json=where)

    assert restored.json() == {"path": "d/x.md"}
    assert listed() == ["a.md", "d/x.md"]
    assert (vault / "d/x.md").read_bytes() == text
    backlinks = authenticated_client.get("/api/notes/d/x.md/backlinks").json()
    assert [link["path"] for link in backlinks] == ["a.md"]
    again = authenticated_client.post("/api/trash/restore", json=where)
    assert again.status_code == 404


def test_a_move_out_of_the_trash_restores_the_note_as_it_was(
    authenticated_client: TestClient, vault: Path
) -> None:
    raw = b"Its own [link](../c.md).\r\n"
    (vault / "d").mkdir()
    (vault / "d/x.md").write_bytes(raw)
    authenticated_client.delete("/api/notes/d/x.md")
    path = authenticated_client.get("/api/trash").json()["notes"][0]["path"]

    def move(**body: str) -> httpx2.Response:
        return authenticated_client.post(f"/api/notes/{path}/move", json=body)

    elsewhere = move(new_path="y.md")
    assert elsewhere.status_code == 400
    assert "can only go back to 'd/x.md'" in elsewhere.json()["detail"]
    assert move(new_path="d/x.md", title="New").status_code == 400
    authenticated_client.put("/api/notes/d/x.md", content="taken")
    assert move(new_path="d/x.md").status_code == 409
    (vault / "d/x.md").unlink()

    restored = move(new_path="d/x.md")

    assert restored.status_code == 200
    assert restored.json()["path"] == "d/x.md"
    assert (vault / "d/x.md").read_bytes() == raw


def test_a_purge_deletes_one_note_for_good(
    authenticated_client: TestClient, vault: Path
) -> None:
    for path in ("a.md", "b.md"):
        authenticated_client.put(f"/api/notes/{path}", content="x")
        authenticated_client.delete(f"/api/notes/{path}")
    trash = authenticated_client.get("/api/trash", params={"limit": 1}).json()
    assert trash["total"] == 2
    [item] = trash["notes"]

    purged = authenticated_client.delete(f"/api/trash/{item['path']}")

    assert purged.status_code == 204
    assert not (vault / item["path"]).exists()
    assert authenticated_client.get("/api/trash").json()["total"] == 1
    assert authenticated_client.delete("/api/trash/a.md").status_code == 400


@pytest.mark.parametrize(
    "path",
    [".obsidian/x.md", ".trash/x.md", ".cerebrum/x.md", ".x.md", "a/.b/x.md"],
)
def test_a_note_in_a_hidden_folder_is_refused(
    authenticated_client: TestClient, vault: Path, path: str
) -> None:
    response = authenticated_client.put(f"/api/notes/{path}", content="content")

    assert response.status_code == 400
    assert response.json()["detail"].startswith(
        ".cerebrum/ holds" if "cerebrum" in path else "Notes can't be saved in a hidden"
    )
    assert not (vault / path).exists()


def test_a_backslash_in_a_new_path_is_refused(
    authenticated_client: TestClient, vault: Path
) -> None:
    response = authenticated_client.put("/api/notes/mem%5Cwin.md", content="content")

    assert response.status_code == 400
    assert "backslash" in response.json()["detail"]
    assert not list(vault.glob("*.md"))


@pytest.mark.parametrize("folder", [".archive", ".trash"])
def test_a_move_into_a_hidden_folder_is_refused(
    authenticated_client: TestClient, vault: Path, folder: str
) -> None:
    authenticated_client.put("/api/notes/x.md", content="content")

    response = authenticated_client.post(
        "/api/notes/x.md/move", json={"new_path": f"{folder}/x.md"}
    )

    assert response.status_code == 400
    assert ("delete a note" in response.json()["detail"]) == (folder == ".trash")
    assert (vault / "x.md").exists()


def test_get_note_version_changes_when_the_file_changes(
    authenticated_client: TestClient, vault: Path
) -> None:
    authenticated_client.put("/api/notes/a.md", content="first")
    before = authenticated_client.get("/api/notes/a.md").json()["version"]
    assert before == hashlib.sha256((vault / "a.md").read_bytes()).hexdigest()

    (vault / "a.md").write_text("changed on disk", encoding="utf-8")

    after = authenticated_client.get("/api/notes/a.md").json()["version"]
    assert after != before
    assert after == hashlib.sha256((vault / "a.md").read_bytes()).hexdigest()


def test_put_with_the_current_base_version_saves_and_returns_a_new_version(
    authenticated_client: TestClient, vault: Path
) -> None:
    loaded = authenticated_client.put("/api/notes/a.md", content="first").json()

    response = authenticated_client.put(
        "/api/notes/a.md",
        content="second",
        headers={"X-Base-Version": loaded["version"]},
    )

    assert response.status_code == 200
    assert "second" in response.json()["content"]
    assert response.json()["version"] != loaded["version"]
    assert (
        response.json()["version"]
        == hashlib.sha256((vault / "a.md").read_bytes()).hexdigest()
    )


def test_put_with_a_stale_base_version_returns_412_and_leaves_the_file(
    authenticated_client: TestClient, vault: Path
) -> None:
    loaded = authenticated_client.put("/api/notes/a.md", content="first").json()
    authenticated_client.put("/api/notes/a.md", content="changed elsewhere")
    on_disk = (vault / "a.md").read_bytes()

    response = authenticated_client.put(
        "/api/notes/a.md",
        content="mine",
        headers={"X-Base-Version": loaded["version"]},
    )

    assert response.status_code == 412
    assert response.json()["detail"] == "The note changed since it was loaded"
    assert (vault / "a.md").read_bytes() == on_disk


def test_put_with_a_base_version_for_a_deleted_note_returns_412_not_404(
    authenticated_client: TestClient, vault: Path
) -> None:
    loaded = authenticated_client.put("/api/notes/a.md", content="first").json()
    authenticated_client.delete("/api/notes/a.md")

    response = authenticated_client.put(
        "/api/notes/a.md",
        content="mine",
        headers={"X-Base-Version": loaded["version"]},
    )

    assert response.status_code == 412
    assert not (vault / "a.md").exists()


def test_put_create_only_on_an_existing_note_returns_412(
    authenticated_client: TestClient, vault: Path
) -> None:
    authenticated_client.put("/api/notes/a.md", content="first")
    on_disk = (vault / "a.md").read_bytes()

    response = authenticated_client.put(
        "/api/notes/a.md", content="mine", headers={"X-Create-Only": "1"}
    )

    assert response.status_code == 412
    assert response.json()["detail"] == "A note already exists at a.md"
    assert (vault / "a.md").read_bytes() == on_disk


def test_put_create_only_on_a_new_path_creates_the_note(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.put(
        "/api/notes/new.md", content="fresh", headers={"X-Create-Only": "1"}
    )

    assert response.status_code == 200
    assert "fresh" in authenticated_client.get("/api/notes/new.md").json()["content"]
    assert [note["path"] for note in authenticated_client.get("/api/notes").json()] == [
        "new.md"
    ]


def test_put_create_only_with_another_value_is_refused(
    authenticated_client: TestClient, vault: Path
) -> None:
    authenticated_client.put("/api/notes/a.md", content="first")

    response = authenticated_client.put(
        "/api/notes/a.md", content="mine", headers={"X-Create-Only": "true"}
    )

    assert response.status_code == 400
    assert "first" in (vault / "a.md").read_text(encoding="utf-8")


def test_put_without_precondition_headers_overwrites(
    authenticated_client: TestClient,
) -> None:
    authenticated_client.put("/api/notes/a.md", content="first")

    response = authenticated_client.put("/api/notes/a.md", content="second")

    assert response.status_code == 200
    assert "second" in authenticated_client.get("/api/notes/a.md").json()["content"]


def test_move_note_returns_the_moved_files_version(
    authenticated_client: TestClient, vault: Path
) -> None:
    authenticated_client.put("/api/notes/a.md", content="---\ntitle: A\n---\nBody.\n")

    response = authenticated_client.post(
        "/api/notes/a.md/move", json={"new_path": "b.md", "title": "B"}
    )

    assert (
        response.json()["version"]
        == hashlib.sha256((vault / "b.md").read_bytes()).hexdigest()
    )


def test_every_refusal_of_a_hidden_path_says_why(
    authenticated_client: TestClient, vault: Path
) -> None:
    (vault / ".x").mkdir()
    (vault / ".x" / "a.md").write_text("- [ ] a\n", encoding="utf-8")

    read = authenticated_client.get("/api/notes/.cerebrum/x.md")
    ticked = authenticated_client.post(
        "/api/tasks/done",
        json={
            "path": ".x/a.md",
            "line": 1,
            "text": "a",
            "done": True,
            "date": "2026-12-24",
        },
    )

    assert (read.status_code, ticked.status_code) == (400, 400)
    assert "server's own files" in read.json()["detail"]
    assert "hidden folder" in ticked.json()["detail"]


def test_a_save_that_waits_for_the_index_holds_nobody_else_up(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting, end = threading.Event(), threading.Event()

    def wait_for_its_turn(*_: object) -> None:
        waiting.set()
        end.wait(10)

    monkeypatch.setattr(notes_api, "upsert_note_in_index", wait_for_its_turn)
    saved: list[int] = []
    save = threading.Thread(
        target=lambda: saved.append(
            authenticated_client.put("/api/notes/a.md", content="text").status_code
        )
    )
    save.start()
    try:
        assert waiting.wait(10)
        started = time.monotonic()
        assert authenticated_client.get("/api/notes").status_code == 200
        assert time.monotonic() - started < 5
    finally:
        end.set()
        save.join(20)
    assert saved == [200]
