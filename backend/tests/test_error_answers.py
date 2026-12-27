"""What refused requests answer: a sentence, and a code that stays."""

from __future__ import annotations

import json
import secrets
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

from cerebrum.settings import get_settings


@pytest.fixture(name="client")
def client_fixture(authenticated_client: TestClient) -> TestClient:
    return authenticated_client


def _code(answer: Any, status: int) -> str:
    assert answer.status_code == status, answer.text
    body = answer.json()
    assert set(body) == {"detail", "code"}
    return str(body["code"])


def _root(client: TestClient) -> Path:
    runtimes = cast(FastAPI, client.app).state.vaults
    return cast(Path, runtimes["default"].config.root)


def test_the_codes_a_program_can_act_on(client: TestClient) -> None:
    note = client.put("/api/notes/a.md", content="x")
    assert note.status_code == 200
    create_only = {"X-Create-Only": "1"}
    stale = {"X-Base-Version": "0"}
    put = client.put
    assert _code(client.get("/api/notes/no.md"), 404) == "note_not_found"
    assert _code(client.get("/api/v/no/notes/a.md"), 404) == "vault_not_found"
    around = client.get("/api/graph?path=no.md")
    assert _code(around, 404) == "note_not_found"
    assert _code(client.get("/api/nowhere"), 404) == "not_found"
    assert _code(put("/api/notes/a.md", headers=create_only), 412) == "note_exists"
    assert _code(put("/api/notes/a.md", headers=stale), 412) == "note_changed"
    assert _code(put("/api/notes/.x/a.md", content="x"), 400) == "invalid_path"
    assert _code(put("/api/notes/b.md", content=b"\xff"), 400) == "invalid_note"
    assert _code(client.get("/api/notes?limit=x"), 422) == "invalid_request"
    assert _code(client.get("/api/notes?cursor=x"), 422) == "invalid_cursor"
    not_allowed = client.post("/api/notes/a.md")
    assert _code(not_allowed, 405) == "method_not_allowed"
    assert not_allowed.headers["allow"]
    signed_out = client.get("/api/notes", headers={"Authorization": "Bearer x"})
    assert _code(signed_out, 401) == "not_signed_in"


def test_a_token_s_limits_have_a_code(client: TestClient) -> None:
    made = client.post("/api/tokens", json={"name": "t", "read_only": True}).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    refused = client.put("/api/notes/a.md", content="x", headers=headers)
    assert _code(refused, 403) == "token_limited"


def test_no_note_can_be_where_a_file_or_folder_is(client: TestClient) -> None:
    root = _root(client)
    (root / "folder.md").mkdir()
    (root / "file").write_text("x")
    for path in ("folder.md", "file/a.md", "file/b/a.md", f"{'é' * 130}.md"):
        assert _code(client.put(f"/api/notes/{path}", content="x"), 400) == (
            "invalid_path"
        ), path
    for path in ("folder.md", f"{'x' * 300}.md", "x/" * 2100 + "a.md"):
        assert _code(client.get(f"/api/notes/{path}"), 400) == "invalid_path"
    assert _code(client.get("/api/notes/file/a.md"), 404) == "note_not_found"
    longest = f"{'é' * 126}.md"
    assert client.put(f"/api/notes/{longest}", content="x").status_code == 200
    # The folder of its files would have a longer name.
    image = client.post(
        f"/api/attachments?note_path={longest}",
        content=b"\x89PNG\r\n\x1a\n",
        headers={"Content-Type": "image/png"},
    )
    assert _code(image, 400) == "invalid_path"


def test_a_move_refused_for_a_broken_character_moves_nothing(
    client: TestClient,
) -> None:
    assert client.put("/api/notes/a.md", content="x").status_code == 200
    for body, code in (
        ({"new_path": "b.md", "title": "\ud800"}, "invalid_note"),
        ({"new_path": "\udce9.md"}, "invalid_path"),
    ):
        answer = client.post(
            "/api/notes/a.md/move",
            content=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        assert _code(answer, 400) == code
    assert [note["path"] for note in client.get("/api/notes").json()] == ["a.md"]
    assert [file.name for file in _root(client).glob("*.md")] == ["a.md"]


def test_a_note_can_be_too_large(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "max_attachment_size_bytes", 0)
    assert client.put("/api/notes/a.md", content="x" * 2**20).status_code == 200
    assert (
        _code(client.put("/api/notes/a.md", content="y" * (2**20 + 1)), 413)
        == "too_large"
    )
    assert "y" not in client.get("/api/notes/a.md").json()["content"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/auth/register", {"username": "\ud800", "password": "p" * 15}),
        ("/api/auth/reset-password", {"token": "\ud800", "password": "p" * 15}),
        ("/api/tasks", {"text": "\ud800", "date": "2027-01-01"}),
    ],
)
def test_half_a_character_is_refused(
    client: TestClient, path: str, body: dict[str, str]
) -> None:
    answer = client.post(
        path,
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code in (400, 422), answer.text


def test_what_the_database_cannot_hold_is_refused(
    client: TestClient,
) -> None:
    who = {"username": "a\x00b", "password": "p" * 15}
    made = client.post("/api/auth/login", json=who)
    assert _code(made, 422) == "invalid_request"

    # Too long for the index on it. Random, as it is compressed first.
    name = secrets.token_urlsafe(9000)
    new = {"username": name, "token_name": "t", "vault": "default"}
    made = client.post("/api/accounts/agents", json=new)
    assert _code(made, 422) == "invalid_request"


def test_a_database_that_is_gone_is_a_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:

    def gone() -> None:
        raise PoolTimeout("couldn't get a connection after 30.00 sec")

    monkeypatch.setattr(client.app.state.database, "connection", gone)
    answer = client.get("/api/notes")
    assert _code(answer, 503) == "unavailable"
    assert "30.00" not in answer.text


def test_a_database_that_does_not_answer_holds_up_nobody_else(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called_in: list[int] = []

    def gone() -> None:
        called_in.append(threading.get_ident())
        raise PoolTimeout("couldn't get a connection")

    database = client.app.state.database  # type: ignore[attr-defined]
    assert database.timeout <= 5
    monkeypatch.setattr(database, "connection", gone)

    async def loop_thread() -> int:
        return threading.get_ident()

    assert client.get("/api/notes").status_code == 503
    assert client.portal is not None
    assert client.portal.call(loop_thread) not in called_in


def test_an_unexpected_error_says_nothing_of_itself(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("secret")

    monkeypatch.setattr("cerebrum.api.notes.read_note", fail)
    quiet = TestClient(cast(FastAPI, client.app), raise_server_exceptions=False)
    answer = quiet.get("/api/notes/a.md", headers=client.headers)
    assert _code(answer, 500) == "server_error"
    assert "secret" not in answer.text
