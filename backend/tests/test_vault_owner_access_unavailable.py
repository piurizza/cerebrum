"""The owner routes of a vault that is gone -- removed, or failed to start --
answer 404 for everyone, its former owner and an admin included, and its
owner no longer counts for the account directory (KTD16, R26)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.mcp_test_support import issue_test_access_token, mcp_test_client
from tests.test_vault_owner_access import Person, _api_token, _person, _rule

_NOT_FOUND = {"detail": "Vault not found", "code": "vault_not_found"}

_Routes = tuple[tuple[str, str, dict[str, str | None] | None], ...]


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder vaults made in the app go in, set before the app starts."""
    base = tmp_path / "runtime-vaults"
    base.mkdir()
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", str(base))
    return base


@pytest.fixture
def admin(
    vault: Path, folders: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """An app signed in as its first account, an admin."""
    del folders
    with mcp_test_client(vault, monkeypatch) as client:
        client.headers["Authorization"] = f"Bearer {issue_test_access_token(client)}"
        yield client


def _routes(vault: str) -> _Routes:
    """The owner routes that name the vault: its rules, its default access
    and its policy."""
    return (
        ("GET", f"/api/vaults/{vault}/rules", None),
        ("PUT", f"/api/vaults/{vault}/access-default", {"access_without_rule": "read"}),
        ("GET", f"/api/vaults/{vault}/policy", None),
    )


def _assert_not_found(
    client: TestClient, vault: str, headers: dict[str, str] | None
) -> None:
    for method, path, body in _routes(vault):
        response = client.request(method, path, json=body, headers=headers)
        assert response.status_code == 404, (method, path, response.text)
        assert response.json() == _NOT_FOUND, (method, path)


def _directory_status(client: TestClient, headers: dict[str, str]) -> int:
    return client.get("/api/account-directory", headers=headers).status_code


def _owner_of_a_new_vault(admin: TestClient, vault: str) -> Person:
    created = admin.post("/api/vaults", json={"name": vault})
    assert created.status_code == 201, created.text
    person = _person(admin, "olga")
    _rule(admin, person.id, vault, "owner")
    return person


def test_the_routes_work_while_the_vault_is_served(admin: TestClient) -> None:
    """The same calls as below, before the vault goes: a 404 later is the
    vault's doing."""
    owner = _owner_of_a_new_vault(admin, "support")

    for method, path, body in _routes("support"):
        for headers in (owner.session, {}):
            response = admin.request(method, path, json=body, headers=headers)
            assert response.status_code == 200, (method, path, response.text)
    assert _directory_status(admin, owner.session) == 200


def test_a_removed_vault_answers_404_to_its_former_owner_and_an_admin(
    admin: TestClient,
) -> None:
    owner = _owner_of_a_new_vault(admin, "support")
    assert admin.delete("/api/vaults/support").status_code == 204

    _assert_not_found(admin, "support", owner.session)
    _assert_not_found(admin, "support", {})


def test_an_owner_whose_only_vault_is_removed_may_not_list_accounts(
    admin: TestClient,
) -> None:
    owner = _owner_of_a_new_vault(admin, "support")
    assert _directory_status(admin, owner.session) == 200
    assert admin.delete("/api/vaults/support").status_code == 204

    assert _directory_status(admin, owner.session) == 403
    assert _directory_status(admin, {}) == 200


@contextmanager
def _restarted_with_a_vault_that_fails_to_start(
    vault: Path, folders: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[TestClient, dict[str, str]]]:
    """Run the app once to make the vault `support` and its owner `olga`,
    turn the vault's folder into a symbolic link (a folder a runtime vault
    may not have, KTD16) and start the app again. Yields the second app's
    admin client and the owner's bearer header, a personal token made
    before the restart."""
    with mcp_test_client(vault, monkeypatch) as first:
        first.headers["Authorization"] = f"Bearer {issue_test_access_token(first)}"
        owner = _owner_of_a_new_vault(first, "support")
        _, token = _api_token(first, owner)
    (folders / "support").rename(tmp_path / "moved")
    (folders / "support").symlink_to(tmp_path / "moved", target_is_directory=True)
    with mcp_test_client(vault, monkeypatch) as second:
        second.headers["Authorization"] = f"Bearer {issue_test_access_token(second)}"
        yield second, token


def test_a_vault_that_failed_to_start_answers_404_to_its_owner_and_an_admin(
    vault: Path, folders: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _restarted_with_a_vault_that_fails_to_start(
        vault, folders, monkeypatch, tmp_path
    ) as (client, owner):
        listed = {v["name"]: v for v in client.get("/api/vaults").json()}
        assert listed["support"]["status"] == "unavailable"

        _assert_not_found(client, "support", owner)
        _assert_not_found(client, "support", {})


def test_an_owner_whose_only_vault_failed_to_start_may_not_list_accounts(
    vault: Path, folders: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _restarted_with_a_vault_that_fails_to_start(
        vault, folders, monkeypatch, tmp_path
    ) as (client, owner):
        assert _directory_status(client, owner) == 403
        assert _directory_status(client, {}) == 200
