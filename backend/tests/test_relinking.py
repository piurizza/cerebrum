"""A move that reads only the notes the index points it to relinks exactly
what a move that reads every note does."""

from __future__ import annotations

import os
import random
import shutil
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.index import relinking
from cerebrum.index.db import connect_in_memory
from cerebrum.index.index_file import IndexFile
from cerebrum.index.indexer import (
    PendingRenameCache,
    apply_watch_batch,
    move_in_index,
    rebuild_index,
)
from cerebrum.index.relinking import notes_to_relink
from cerebrum.notes import service
from cerebrum.notes.service import iter_note_paths, move_note
from tests.index_support import index_sql

FOLDERS = ["", "a/", "b/", "a/deep/"]
# Few names, so that many notes share one; case and accents included.
NAMES = ["Idea", "idea", "Plan", "Caffè", "Caffe\u0300", "Release 1.2"]


def _write(vault: Path, path: str, content: str) -> None:
    file = vault / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")


def _files(vault: Path) -> dict[str, str]:
    return {
        path: (vault / path).read_text(encoding="utf-8")
        for path in iter_note_paths(vault)
    }


def _some_links(rng: random.Random, source: str, paths: Sequence[str]) -> str:
    lines = []
    for _ in range(rng.randrange(5)):
        path = rng.choice(paths)
        stem = path.removesuffix(".md")
        relative = os.path.relpath(path, os.path.dirname(source) or ".")
        lines.append(
            rng.choice(
                [
                    f"[x](<{relative}>)",
                    f"[[{stem}]]",
                    f"[[{stem.rsplit('/', maxsplit=1)[-1]}]]",
                    f"![[{stem.rsplit('/', maxsplit=1)[-1].upper()}.md#Part|name]]",
                    f"[[/{stem}]]",
                    "[[Nowhere]]",
                ]
            )
        )
    return "\n\n".join(lines) + "\n"


def _indexed(vault: Path) -> IndexFile:
    # Dated in the past: a note saved moments ago is always read.
    for path in iter_note_paths(vault):
        os.utime(vault / path, (1_000_000, 1_000_000))
    conn = connect_in_memory()
    rebuild_index(conn, vault)
    return conn


@pytest.mark.parametrize("seed", range(30))
def test_moves_relink_the_same_with_the_index_as_without(
    tmp_path: Path, seed: int
) -> None:
    rng = random.Random(seed)
    full, narrow = tmp_path / "full", tmp_path / "narrow"
    paths = sorted({f"{rng.choice(FOLDERS)}{rng.choice(NAMES)}.md" for _ in range(9)})
    for path in paths:
        _write(full, path, _some_links(rng, path, paths))
    shutil.copytree(full, narrow)
    conn = _indexed(narrow)

    for _ in range(4):
        now = list(iter_note_paths(full))
        old = rng.choice(now)
        new = f"{rng.choice(FOLDERS)}{rng.choice([*NAMES, 'New'])}.md"
        if (full / new).exists():
            continue
        _, relinked = move_note(full, old, new)
        _, relinked_narrow = move_note(
            narrow, old, new, notes_to_read=notes_to_relink(conn)
        )
        move_in_index(conn, narrow, (old, new), relinked_narrow)

        assert relinked_narrow == relinked
        assert _files(narrow) == _files(full)


@pytest.mark.parametrize("seed", range(10))
def test_a_renamed_folder_relinks_the_same_with_the_index_as_without(
    tmp_path: Path, seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    full, narrow = tmp_path / "full", tmp_path / "narrow"
    paths = sorted({f"{rng.choice(FOLDERS)}{rng.choice(NAMES)}.md" for _ in range(9)})
    paths = sorted({*paths, "a/One.md", "a/deep/Two.md", "Out.md"})
    for path in paths:
        # Its own first line, so that each file pairs with itself only.
        links = _some_links(rng, path, ["a/One.md", *paths])
        _write(full, path, f"This is {path}\n\n{links}")
    shutil.copytree(full, narrow)
    moved = [path for path in paths if path.startswith("a/")]

    for vault, index_narrows in ((full, False), (narrow, True)):
        with monkeypatch.context() as patch:
            if not index_narrows:
                patch.setattr(
                    "cerebrum.index.indexer.notes_to_relink", lambda _conn: None
                )
            conn = _indexed(vault)
            (vault / "a").rename(vault / "renamed")
            batch = {*moved, *(path.replace("a/", "renamed/", 1) for path in moved)}
            apply_watch_batch(conn, vault, batch, PendingRenameCache(60))

    assert _files(narrow) == _files(full)


@pytest.mark.parametrize("seen", ["at once", "in two batches", "by a rescan"])
def test_a_renamed_folder_keeps_the_links_between_its_notes(
    vault: Path, seen: str
) -> None:
    # They link to each other: whichever is taken first, the other is
    # already at its new place on disk while its own move is still to come.
    names = ("One", "Two", "Three")
    text = "\n".join(f"[{name}]({name}.md) [[{name}]]" for name in names)
    for name in names:
        _write(vault, f"a/{name}.md", f"{name}: [Out](../Out.md)\n{text}\n")
    _write(vault, "a/deep/Four.md", "[One](../One.md) [Out](../../Out.md)\n")
    _write(vault, "Out.md", "[One](a/One.md) [Four](a/deep/Four.md)\n")
    before = _files(vault)
    conn = _indexed(vault)

    (vault / "a").rename(vault / "renamed")
    moved = [path for path in before if path.startswith("a/")]
    arrived = {path.replace("a/", "renamed/", 1) for path in moved}
    pending = PendingRenameCache(60)
    if seen == "at once":
        apply_watch_batch(conn, vault, {*moved, *arrived}, pending)
    else:
        apply_watch_batch(conn, vault, set(moved), pending)
        if seen == "by a rescan":
            rebuild_index(conn, vault, pending)
        else:
            apply_watch_batch(conn, vault, arrived, pending)

    after = _files(vault)
    assert after.pop("Out.md") == "[One](renamed/One.md) [Four](renamed/deep/Four.md)\n"
    # Nothing else had to change: the notes moved together.
    assert after == {path.replace("a/", "renamed/", 1): before[path] for path in moved}


def _read_for_move(vault: Path, conn: IndexFile, old: str, new: str) -> list[str]:
    picked: list[str] = []

    def spy(*args: object) -> Sequence[str]:
        picked.extend(notes_to_relink(conn)(*args))  # type: ignore[arg-type]
        return picked

    move_note(vault, old, new, notes_to_read=spy)
    return sorted(set(picked) - {new})


def _small_vault(vault: Path) -> None:
    _write(vault, "hub.md", "Hub\n")
    _write(vault, "markdown.md", "[Hub](hub.md)\n")
    _write(vault, "wiki.md", "[[Hub]]\n")
    _write(vault, "new-name.md", "[[Centre]]\n")
    _write(vault, "other.md", "[Wiki](wiki.md)\n")


def test_only_notes_that_can_be_concerned_are_read(vault: Path) -> None:
    _small_vault(vault)
    conn = _indexed(vault)

    read = _read_for_move(vault, conn, "hub.md", "folder/Centre.md")

    assert read == ["markdown.md", "new-name.md", "wiki.md"]


def test_a_note_the_index_does_not_know_yet_is_relinked(vault: Path) -> None:
    _small_vault(vault)
    conn = _indexed(vault)
    _write(vault, "added.md", "[Hub](hub.md)\n")
    _write(vault, "other.md", "Now links to [Hub](hub.md)\n")
    os.utime(vault / "other.md", (1_000, 1_000))

    move_note(vault, "hub.md", "centre.md", notes_to_read=notes_to_relink(conn))

    for path in ("added.md", "other.md"):
        assert "(centre.md)" in (vault / path).read_text(encoding="utf-8")


def test_a_second_save_with_the_date_of_the_first_is_relinked(vault: Path) -> None:
    _small_vault(vault)
    conn = _indexed(vault)
    now = time.time()
    os.utime(vault / "other.md", (now, now))
    rebuild_index(conn, vault)
    _write(vault, "other.md", "Now links to [Hub](hub.md)\n")
    os.utime(vault / "other.md", (now, now))

    move_note(vault, "hub.md", "centre.md", notes_to_read=notes_to_relink(conn))

    assert "(centre.md)" in (vault / "other.md").read_text(encoding="utf-8")


def test_a_move_relinks_when_the_index_fails(vault: Path) -> None:
    _small_vault(vault)
    conn = _indexed(vault)
    index_sql(conn, "DROP TABLE wikilinks")

    move_note(vault, "hub.md", "centre.md", notes_to_read=notes_to_relink(conn))

    assert "(centre.md)" in (vault / "markdown.md").read_text(encoding="utf-8")
    assert "[[centre]]" in (vault / "wiki.md").read_text(encoding="utf-8")


def test_every_note_is_read_until_the_index_is_built(vault: Path) -> None:
    _small_vault(vault)
    conn = _indexed(vault)
    index_sql(conn, "PRAGMA user_version = 1")

    read = _read_for_move(vault, conn, "hub.md", "centre.md")

    assert read == ["markdown.md", "new-name.md", "other.md", "wiki.md"]


def test_the_move_route_reads_only_what_it_must(
    authenticated_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path, text in (("hub.md", "Hub"), ("l.md", "[[hub]]"), ("o.md", "Other")):
        authenticated_client.put(f"/api/notes/{path}", content=text)
    # As if saved long ago: a note saved moments ago is always read.
    monkeypatch.setattr(relinking, "_COARSEST_CLOCK_SECONDS", -1_000)
    read: list[str] = []
    real = service.read_note_text

    def spy(file: Path) -> str:
        read.append(file.name)
        return real(file)

    monkeypatch.setattr(service, "read_note_text", spy)

    response = authenticated_client.post(
        "/api/notes/hub.md/move", json={"new_path": "centre.md"}
    )

    assert response.status_code == 200
    assert "l.md" in read
    assert "o.md" not in read
    linking = authenticated_client.get("/api/notes/l.md").json()["content"]
    assert "[[centre]]" in linking
