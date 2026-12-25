"""`GET /api/notes/{path}/version`: whether an open note changed on disk."""

from pathlib import Path

from fastapi.testclient import TestClient


def test_it_is_the_version_of_the_note_and_follows_the_file(
    authenticated_client: TestClient, vault: Path
) -> None:
    client = authenticated_client
    client.put("/api/notes/sub/a.md", content="one")
    url = "/api/notes/sub/a.md"
    before = client.get(f"{url}/version").json()
    assert before == {"version": client.get(url).json()["version"]}
    (vault / "sub/a.md").write_text("two")
    after = client.get(f"{url}/version").json()
    assert after != before and after["version"] == client.get(url).json()["version"]


def test_a_note_that_is_gone_or_no_note(authenticated_client: TestClient) -> None:
    assert authenticated_client.get("/api/notes/no.md/version").status_code == 404
    assert authenticated_client.get("/api/notes/no.txt/version").status_code == 400
