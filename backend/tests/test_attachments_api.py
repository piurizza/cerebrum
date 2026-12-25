from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from cerebrum.main import create_app
from cerebrum.settings import get_settings
from tests.mcp_test_support import issue_test_access_token, wait_for_indexing

# Minimal valid PNG signature -- matches test_attachments_service.py's
# convention: the 8-byte header is all `_content_matches` inspects, so
# it doesn't need to be a decodable image.
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"rest-of-file-does-not-matter-for-this-test"


def _create_note(client: TestClient, path: str = "idea.md") -> None:
    response = client.put(f"/api/notes/{path}", content="# Idea\n")
    assert response.status_code == 200


def _upload(
    client: TestClient, note_path: str, content: bytes = _PNG_BYTES
) -> httpx2.Response:
    return client.post(
        "/api/attachments",
        params={"note_path": note_path},
        content=content,
        headers={"Content-Type": "image/png"},
    )


@pytest.fixture
def small_cap_client(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Same construction as conftest's `client` + `authenticated_client`
    fixtures, but with `max_attachment_size_bytes` overridden to a small
    value via `MAX_ATTACHMENT_SIZE_BYTES` -- there's no `app.dependency_
    overrides` hook for `get_settings` in this codebase (it's called
    directly as a module-level function, not injected via `Depends`), so
    an env-var override plus `get_settings.cache_clear()` is the same
    mechanism the base `client` fixture already uses for the other
    required settings.
    """
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    monkeypatch.setenv("MAX_ATTACHMENT_SIZE_BYTES", "10")
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        wait_for_indexing(test_client)
        token = issue_test_access_token(test_client)
        test_client.headers.update({"Authorization": f"Bearer {token}"})
        yield test_client
    get_settings.cache_clear()


def test_upload_then_get_roundtrip(authenticated_client: TestClient) -> None:
    _create_note(authenticated_client)

    upload_response = _upload(authenticated_client, "idea.md")

    assert upload_response.status_code == 200
    body = upload_response.json()
    assert "path" in body

    get_response = authenticated_client.get(f"/api/attachments/{body['path']}")
    assert get_response.status_code == 200
    assert get_response.content == _PNG_BYTES
    assert get_response.headers["content-type"] == "image/png"


def test_upload_for_missing_note_returns_404_and_writes_nothing(
    authenticated_client: TestClient, vault: Path
) -> None:
    upload_response = _upload(authenticated_client, "missing.md")

    assert upload_response.status_code == 404
    assert not (vault / "missing.attachments").exists()
    # `.cerebrum` (the index/auth DB dir) is created by app startup, not by
    # this route -- confirming no *other* entry (note file, attachments
    # dir) was written is the actual assertion here.
    assert [entry.name for entry in vault.iterdir()] == [".cerebrum"]


def test_upload_exceeding_size_cap_returns_413(small_cap_client: TestClient) -> None:
    _create_note(small_cap_client)

    upload_response = _upload(small_cap_client, "idea.md")

    assert upload_response.status_code == 413


def test_upload_with_spoofed_content_length_returns_413_without_consuming_body(
    authenticated_client: TestClient, vault: Path
) -> None:
    # httpx2 (unlike some HTTP client libraries) does NOT recompute
    # Content-Length when the caller sets it explicitly -- verified
    # separately with an httpx2.MockTransport handler that observed the
    # spoofed value arriving unchanged server-side. That means this *can*
    # isolate the early Content-Length guard from the general
    # over-the-cap path: the default (10MB) cap is used here, the real
    # body is tiny and well under it, and only the declared header lies
    # about the size -- so a 413 here can only come from the early-out
    # branch (`request.stream()` is never reached to run save_attachment's
    # own running-total check, which would need actual oversized bytes to
    # ever fire).
    _create_note(authenticated_client)

    upload_response = authenticated_client.post(
        "/api/attachments",
        params={"note_path": "idea.md"},
        content=_PNG_BYTES,
        headers={
            "Content-Type": "image/png",
            "content-length": str(10_000_000 + 1),
        },
    )

    assert upload_response.status_code == 413
    assert not (vault / "idea.attachments").exists()


def test_upload_with_disallowed_content_type_returns_415(
    authenticated_client: TestClient,
) -> None:
    _create_note(authenticated_client)

    upload_response = authenticated_client.post(
        "/api/attachments",
        params={"note_path": "idea.md"},
        content=b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        headers={"Content-Type": "image/svg+xml"},
    )

    assert upload_response.status_code == 415


_OFFICE = "application/vnd.openxmlformats-officedocument."


def _office_file(part: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(part, "<x/>")
    return buffer.getvalue()


_DOCX = _office_file("word/document.xml")


@pytest.mark.parametrize(
    ("content_type", "content", "suffix"),
    [
        ("application/pdf", b"%PDF-1.4 ...", ".pdf"),
        (f"{_OFFICE}wordprocessingml.document", _DOCX, ".docx"),
        (
            f"{_OFFICE}spreadsheetml.sheet",
            _office_file("xl/workbook.xml"),
            ".xlsx",
        ),
        (
            f"{_OFFICE}presentationml.presentation",
            _office_file("ppt/presentation.xml"),
            ".pptx",
        ),
        ("text/csv", "città;1\n".encode("cp1252"), ".csv"),
    ],
)
def test_a_document_is_a_download(
    authenticated_client: TestClient, content_type: str, content: bytes, suffix: str
) -> None:
    _create_note(authenticated_client)
    uploaded = authenticated_client.post(
        "/api/attachments",
        params={"note_path": "idea.md"},
        content=content,
        headers={"Content-Type": content_type},
    )
    assert uploaded.status_code == 200, uploaded.text
    path = uploaded.json()["path"]
    assert path.endswith(suffix)

    got = authenticated_client.get(f"/api/attachments/{path}")
    assert got.content == content
    assert got.headers["content-type"].split(";")[0] == content_type
    assert got.headers["content-disposition"].startswith("attachment;")
    assert got.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("application/pdf", b"<html>"),
        ("application/pdf", _DOCX),
        (f"{_OFFICE}spreadsheetml.sheet", _DOCX),
        (f"{_OFFICE}wordprocessingml.document", b"PK\x03\x04 and no more"),
        ("text/csv", b"a\0b"),
    ],
)
def test_a_document_that_is_something_else_is_refused(
    authenticated_client: TestClient, vault: Path, content_type: str, content: bytes
) -> None:
    _create_note(authenticated_client)
    refused = authenticated_client.post(
        "/api/attachments",
        params={"note_path": "idea.md"},
        content=content,
        headers={"Content-Type": content_type},
    )
    assert refused.status_code == 415
    assert "PDF" in refused.json()["detail"]
    assert not (vault / "idea.attachments").exists()


def test_a_page_put_in_the_folder_by_hand_is_only_downloaded(
    authenticated_client: TestClient, vault: Path
) -> None:
    folder = vault / "idea.attachments"
    folder.mkdir()
    (folder / "x.html").write_text("<script>alert(1)</script>")
    got = authenticated_client.get("/api/attachments/idea.attachments/x.html")
    assert got.headers["content-type"] == "application/octet-stream"
    assert got.headers["content-disposition"] == 'attachment; filename="x.html"'


def test_a_document_elsewhere_in_the_vault_is_not_served(
    authenticated_client: TestClient, vault: Path
) -> None:
    (vault / "salaries.xlsx").write_bytes(_DOCX)
    got = authenticated_client.get("/api/attachments/salaries.xlsx")
    assert got.status_code == 404


def test_get_missing_attachment_returns_404(authenticated_client: TestClient) -> None:
    response = authenticated_client.get("/api/attachments/idea.attachments/missing.png")

    assert response.status_code == 404


def test_get_attachment_includes_nosniff_header(
    authenticated_client: TestClient,
) -> None:
    _create_note(authenticated_client)
    upload_response = _upload(authenticated_client, "idea.md")
    path = upload_response.json()["path"]

    get_response = authenticated_client.get(f"/api/attachments/{path}")

    assert get_response.headers["x-content-type-options"] == "nosniff"


def test_upload_requires_authentication(client: TestClient) -> None:
    response = _upload(client, "idea.md")

    assert response.status_code == 401


def test_get_attachment_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/attachments/idea.attachments/whatever.png")

    assert response.status_code == 401


def test_upload_does_not_modify_note_content(authenticated_client: TestClient) -> None:
    _create_note(authenticated_client)
    before = authenticated_client.get("/api/notes/idea.md").json()["content"]

    _upload(authenticated_client, "idea.md")

    after = authenticated_client.get("/api/notes/idea.md").json()["content"]
    assert after == before


def test_image_outside_attachments_is_served_and_found(
    authenticated_client: TestClient, vault: Path
) -> None:
    (vault / "photos").mkdir()
    (vault / "photos" / "cat.png").write_bytes(_PNG_BYTES)

    found = authenticated_client.get(
        "/api/attachments/find", params={"name": "cat.png", "from": "idea.md"}
    )
    assert found.status_code == 200
    assert found.json() == {"path": "photos/cat.png"}

    served = authenticated_client.get(f"/api/attachments/{found.json()['path']}")
    assert served.status_code == 200
    assert served.content == _PNG_BYTES


@pytest.mark.parametrize(
    "path", [".cerebrum/auth.sqlite3", ".cerebrum/index.sqlite3", "idea.md"]
)
def test_vault_internals_and_notes_are_never_served(
    authenticated_client: TestClient, path: str
) -> None:
    _create_note(authenticated_client)

    assert authenticated_client.get(f"/api/attachments/{path}").status_code == 404


def test_find_returns_404_when_no_image_matches(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.get(
        "/api/attachments/find", params={"name": "missing.png"}
    )

    assert response.status_code == 404


def test_find_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/attachments/find", params={"name": "cat.png"})

    assert response.status_code == 401


def test_find_picks_the_image_next_to_the_linking_note(
    authenticated_client: TestClient, vault: Path
) -> None:
    for folder in ("a", "b"):
        (vault / folder).mkdir()
        (vault / folder / "cat.png").write_bytes(_PNG_BYTES)

    response = authenticated_client.get(
        "/api/attachments/find", params={"name": "cat.png", "from": "b/idea.md"}
    )

    assert response.json() == {"path": "b/cat.png"}


def test_a_hidden_note_takes_and_serves_no_attachments(
    authenticated_client: TestClient, vault: Path
) -> None:
    _create_note(authenticated_client)
    uploaded = _upload(authenticated_client, "idea.md").json()["path"]
    assert authenticated_client.delete("/api/notes/idea.md").status_code == 204
    [item] = authenticated_client.get("/api/trash").json()["notes"]
    folder = item["path"].removesuffix("/idea.md")

    assert _upload(authenticated_client, item["path"]).status_code == 400
    (vault / "seen.md").symlink_to(vault / item["path"])
    assert _upload(authenticated_client, "seen.md").status_code == 400
    hidden = f"{folder}/{uploaded}"
    assert (vault / hidden).is_file()
    assert authenticated_client.get(f"/api/attachments/{hidden}").status_code == 404
