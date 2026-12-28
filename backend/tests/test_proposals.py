"""Changes that wait for someone with write access (`proposals.py`)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP

from cerebrum import proposals
from cerebrum.accounts.vault_access import MAIN_VAULT_KEY
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.history import recorder
from cerebrum.index.index_file import IndexFile
from cerebrum.proposals import VaultProposals
from cerebrum.settings import get_settings
from tests.accounts_sql import run
from tests.mcp_test_support import (
    add_accounts,
    extra_vaults_env,
    issue_test_access_token,
    member_mcp,
)
from tests.postgres_support import attach_history
from tests.test_mcp_tools import _call, _write_note
from tests.test_vault_routes import sign_up_member, vault_config
from tests.vault_rows import add_rule

_NOTE = "---\ntitle: a\n---\none\ntwo\nthree\n"

Headers = dict[str, str]


@pytest.fixture(name="admin")
def _admin(client: TestClient, vault: Path) -> TestClient:
    _write_note(vault, "a.md", _NOTE)
    _write_note(vault, "b.md", _NOTE)
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _give(admin: TestClient, username: str, role: str) -> None:
    db: AccountsStore = admin.app.state.auth_db  # type: ignore[attr-defined]
    found = run(db, "SELECT id FROM users WHERE username = %s", (username,))
    add_rule(db, int(found.fetchone()["id"]), MAIN_VAULT_KEY, role)


@pytest.fixture(name="member")
def _member(admin: TestClient) -> Headers:
    headers = sign_up_member(admin)
    _give(admin, "member", "propose")
    return headers


def _propose(
    admin: TestClient, member: Headers, path: str, text: str, **more: str
) -> dict[str, Any]:
    answer = admin.put(f"/api/notes/{path}", content=text, headers={**member, **more})
    assert answer.status_code == 202, answer.text
    return dict(answer.json())


def _read(admin: TestClient, proposal: dict[str, Any], **headers: str) -> Any:
    return admin.get(f"/api/proposals/{proposal['id']}", headers=headers).json()


def _accept(
    admin: TestClient, read: dict[str, Any], text: str | None = None
) -> httpx2.Response:
    return admin.post(
        f"/api/proposals/{read['id']}/accept",
        json={
            "revision": read["revision"],
            "version": read["current_version"],
            "text": text,
        },
    )


@pytest.fixture(name="_history")
def _with_history(vault: Path) -> Iterator[None]:
    attach_history(vault)
    yield
    recorder.detach(vault)


def test_an_accepted_edit_is_saved_under_its_authors_name(
    admin: TestClient, member: Headers, vault: Path, _history: None
) -> None:
    made = _propose(admin, member, "a.md", _NOTE.replace("two", "TWO"))
    assert (made["kind"], made["state"], made["author"]) == ("edit", "open", "member")
    assert "two" in (vault / "a.md").read_text()

    read = _read(admin, made)
    assert read["base_text"] == read["current_text"]
    accepted = _accept(admin, read)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["state"] == "accepted"
    assert accepted.json()["decided_by"] != "member"
    assert "TWO" in (vault / "a.md").read_text()
    assert admin.get("/api/search", params={"q": "TWO"}).json()
    versions = admin.get("/api/notes/a.md/history").json()["versions"]
    assert (versions[0]["username"], versions[0]["channel"]) == ("member", "proposal")
    # Its texts are in the note and the history now.
    assert _read(admin, made)["text"] is None
    assert _accept(admin, read).status_code == 409


def test_new_notes_and_deletions_can_be_proposed(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    new = _propose(admin, member, "x/new.md", "hello\n")
    assert new["kind"] == "create"
    assert not (vault / "x").exists()
    assert _accept(admin, _read(admin, new)).status_code == 200
    assert "hello" in (vault / "x/new.md").read_text()

    gone = admin.delete("/api/notes/a.md", headers=member)
    assert (gone.status_code, gone.json()["kind"]) == (202, "delete")
    assert (vault / "a.md").exists()
    assert _accept(admin, _read(admin, gone.json())).status_code == 200
    assert not (vault / "a.md").exists()
    assert admin.get("/api/trash").json()["total"] == 1


def test_a_second_change_replaces_the_open_one(
    admin: TestClient, member: Headers
) -> None:
    first = _propose(admin, member, "a.md", "first")
    old = _read(admin, first)
    second = _propose(admin, member, "a.md", "second")

    assert second["id"] == first["id"]
    assert admin.get("/api/proposals").json()["total"] == 1
    # Whoever read the first text does not accept the second.
    refused = _accept(admin, old)
    assert refused.status_code == 409
    assert "read it again" in refused.json()["detail"]
    assert _read(admin, second)["text"] == "second"


def test_a_change_to_the_note_since_has_to_be_seen(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    read = _read(admin, _propose(admin, member, "a.md", _NOTE.replace("two", "TWO")))
    admin.put("/api/notes/a.md", content=_NOTE.replace("three", "THREE"))

    assert _accept(admin, read).status_code == 412
    assert "TWO" not in (vault / "a.md").read_text()

    fresh = _read(admin, read)
    assert fresh["base_version"] != fresh["current_version"]
    both = _NOTE.replace("two", "TWO").replace("three", "THREE")
    assert _accept(admin, fresh, both).status_code == 200
    assert "TWO\nTHREE" in (vault / "a.md").read_text()


def test_a_note_made_since_is_not_overwritten(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    read = _read(admin, _propose(admin, member, "new.md", "mine"))
    admin.put("/api/notes/new.md", content="theirs")
    assert _accept(admin, read).status_code == 412
    assert "theirs" in (vault / "new.md").read_text()


def test_a_rejected_one_tells_its_author_why(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    made = _propose(admin, member, "a.md", "worse")
    url = f"/api/proposals/{made['id']}/reject"
    assert admin.post(url, json={"revision": 1, "reason": ""}).status_code == 422
    assert admin.post(url, json={"revision": 1, "reason": "no"}).status_code == 200

    (seen,) = admin.get(
        "/api/proposals", params={"state": "decided"}, headers=member
    ).json()["proposals"]
    assert (seen["state"], seen["reason"]) == ("rejected", "no")
    assert _read(admin, made, **member)["text"] == "worse"
    assert "one" in (vault / "a.md").read_text()
    # Another one can be made.
    assert _propose(admin, member, "a.md", "better")["id"] != made["id"]


def test_only_its_author_changes_or_withdraws_one(
    admin: TestClient, member: Headers
) -> None:
    made = _propose(admin, member, "a.md", "text")
    url = f"/api/proposals/{made['id']}"
    version = _read(admin, made)["current_version"]
    body = {"revision": 1, "text": "other", "version": version}
    assert admin.put(url, json=body).status_code == 403
    assert admin.post(f"{url}/withdraw").status_code == 403

    changed = admin.put(url, json=body, headers=member)
    assert (changed.status_code, changed.json()["revision"]) == (200, 2)
    assert admin.put(url, json=body, headers=member).status_code == 409
    withdrawn = admin.post(f"{url}/withdraw", headers=member)
    assert withdrawn.json()["state"] == "withdrawn"
    assert admin.post(f"{url}/withdraw", headers=member).status_code == 409


def test_a_revised_text_is_made_from_the_note_its_author_saw(
    admin: TestClient, member: Headers
) -> None:
    made = _propose(admin, member, "a.md", _NOTE.replace("two", "TWO"))
    admin.put("/api/notes/a.md", content=_NOTE.replace("two", "2"))
    url = f"/api/proposals/{made['id']}"
    read = _read(admin, made)
    body = {"revision": 1, "text": "both", "version": read["base_version"]}
    assert admin.put(url, json=body, headers=member).status_code == 412

    body["version"] = read["current_version"]
    assert admin.put(url, json=body, headers=member).status_code == 200
    read = _read(admin, made)
    assert read["base_version"] == read["current_version"]
    assert "2" in read["base_text"]


def test_a_note_that_cannot_be_read_leaves_its_proposal_readable(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    made = _propose(admin, member, "a.md", "x")
    (vault / "a.md").write_bytes(b"\xff\xfe")
    read = _read(admin, made)
    assert (read["current_version"], read["text"]) == (None, "x")
    assert "UTF-8" in read["problem"]
    assert _accept(admin, read).status_code == 412
    url = f"/api/proposals/{made['id']}/withdraw"
    assert admin.post(url, headers=member).status_code == 200


def test_others_who_may_not_write_see_none_of_it(
    admin: TestClient, member: Headers
) -> None:
    made = _propose(admin, member, "a.md", "text")
    other = sign_up_member(admin, "other")
    for role in ("propose", "read"):
        _give(admin, "other", role)
        assert admin.get("/api/proposals", headers=other).json()["total"] == 0
        for method, end, body in (
            ("GET", "", None),
            ("POST", "/withdraw", None),
            ("PUT", "", {"revision": 1, "text": "x", "version": None}),
            ("POST", "/accept", {"revision": 1, "version": None}),
            ("POST", "/reject", {"revision": 1, "reason": "x"}),
        ):
            url = f"/api/proposals/{made['id']}{end}"
            answer = admin.request(method, url, json=body, headers=other)
            assert answer.status_code in (403, 404), (role, method, end)
    # Its author doesn't accept it either.
    body = {"revision": 1, "version": None}
    own = f"/api/proposals/{made['id']}/accept"
    assert admin.post(own, json=body, headers=member).status_code == 403


def test_the_conditions_of_a_save_hold_for_a_proposal(
    admin: TestClient, member: Headers
) -> None:
    def refused(path: str, text: str, **headers: str) -> int:
        url = f"/api/notes/{path}"
        return admin.put(url, content=text, headers={**member, **headers}).status_code

    create_only = {"X-Create-Only": "1"}
    assert refused("a.md", "x", **create_only) == 412
    assert refused("a.md", "x", **{"X-Base-Version": "0" * 64}) == 412
    assert refused("a.txt", "x") == 400
    _propose(admin, member, "new.md", "mine")
    assert refused("new.md", "", **create_only) == 409
    assert admin.delete("/api/notes/none.md", headers=member).status_code == 404


def test_what_one_account_can_leave_open_is_limited(
    admin: TestClient, member: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proposals, "MOST_OPEN", 1)
    monkeypatch.setattr(proposals, "MOST_CHARACTERS", 10)
    _propose(admin, member, "a.md", "x")
    _propose(admin, member, "a.md", "y")
    for path, text in (("b.md", "x"), ("a.md", "x" * 11)):
        answer = admin.put(f"/api/notes/{path}", content=text, headers=member)
        assert answer.status_code == 422


def test_a_move_takes_the_proposals_along(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    made = _propose(admin, member, "a.md", _NOTE.replace("two", "TWO"))
    admin.post("/api/notes/a.md/move", json={"new_path": "moved.md"})
    read = _read(admin, made)
    assert read["path"] == "moved.md"
    assert _accept(admin, read, read["text"]).status_code == 200
    assert "TWO" in (vault / "moved.md").read_text()


def test_the_vault_list_counts_what_waits(admin: TestClient, member: Headers) -> None:
    def waiting(headers: Headers | None = None) -> int:
        (info,) = admin.get("/api/vaults", headers=headers).json()
        return int(info["open_proposals"])

    assert waiting() == waiting(member) == 0
    made = _propose(admin, member, "a.md", "x")
    other = sign_up_member(admin, "other")
    _give(admin, "other", "propose")
    assert (waiting(), waiting(member), waiting(other)) == (1, 1, 0)
    listed = admin.get("/api/proposals", params={"path": "b.md"}).json()
    assert listed["total"] == 0
    admin.post(f"/api/proposals/{made['id']}/withdraw", headers=member)
    assert waiting() == 0


# Over MCP.


@pytest.fixture(name="agent")
def _agent(
    vault: Path,
    db: IndexFile,
    auth_db: AccountsStore,
    monkeypatch: pytest.MonkeyPatch,
    mcp_caller: Callable[..., None],
) -> Iterator[tuple[FastMCP, AccountsStore, Path]]:
    work = extra_vaults_env(vault, monkeypatch)["work"]
    _write_note(work, "a.md", _NOTE)
    with member_mcp(db, auth_db, monkeypatch) as (mcp, member_id):
        mcp_caller(member_id)
        add_rule(auth_db, int(member_id), vault_config().name, "propose")
        yield mcp, auth_db, work


def _tool(mcp: FastMCP, name: str, **args: object) -> Any:
    result = _call(mcp, name, {**args, "vault": "work"}, raise_on_error=False)
    if result.is_error:
        return result.content[0].text  # type: ignore[union-attr]
    return result.structured_content or result.content[0].text  # type: ignore[union-attr]


def test_an_assistants_second_edit_keeps_its_first(
    agent: tuple[FastMCP, AccountsStore, Path],
) -> None:
    mcp, _, work = agent
    before = (work / "a.md").read_bytes()
    said = _tool(mcp, "edit-note", path="a.md", old_text="one", new_text="ONE")
    assert said.startswith("Proposed as 1: 'a.md' stays as it is")
    _tool(mcp, "append-to-note", path="a.md", content="four")
    _tool(mcp, "edit-note", path="a.md", old_text="two", new_text="TWO")

    assert (work / "a.md").read_bytes() == before
    text = _call(mcp, "list-proposals", {"id": 1, "vault": "work"})
    shown = str(text.content[0].text)  # type: ignore[union-attr]
    assert all(word in shown for word in ("ONE", "TWO", "four"))
    assert "already proposed" not in _tool(
        mcp, "create-note", path="new.md", content="x"
    )
    assert "already proposed" in _tool(mcp, "create-note", path="new.md", content="y")
    assert _tool(mcp, "withdraw-proposal", id=1) == "Withdrew proposal 1 for 'a.md'"
    assert "only your proposal 2" in _tool(
        mcp, "update-note", path="new.md", content="y", base_version="*"
    )
    said = _tool(mcp, "append-to-note", path="new.md", content="y")
    assert said.startswith("Proposed as 2: ")
    for told in ("Proposed as 3: ", "Proposed as 3, in place of what you proposed"):
        said = _tool(mcp, "update-note", path="a.md", content="y", base_version="*")
        assert said.startswith(told)
    assert "already withdrawn" in _tool(mcp, "withdraw-proposal", id=1)


def test_edits_at_the_same_time_are_all_in_it(
    auth_db: AccountsStore, vault: Path
) -> None:
    _write_note(vault, "a.md", "start")
    config = replace(get_settings().vault_configs()[0], root=vault)
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO vaults (key, source, created_at)"
            " VALUES ('@main', 'main', now()) ON CONFLICT DO NOTHING"
        )
    member_id = add_accounts(auth_db)[1]
    caller = Caller(user_id=member_id)
    store = VaultProposals(auth_db, config)

    def add(n: int) -> None:
        store.modify(caller, "mcp", "a.md", lambda text: f"{text} {n}")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(add, range(40)))
    mine = store.open_for(int(member_id), "a.md")
    assert mine is not None and mine.text is not None
    assert len(mine.text.split()) == 41


def test_the_tools_are_listed_only_to_who_can_propose(
    agent: tuple[FastMCP, AccountsStore, Path],
) -> None:
    mcp, auth_db, _ = agent

    async def names() -> set[str]:
        async with Client(mcp) as client:
            return {tool.name for tool in await client.list_tools()}

    assert {"list-proposals", "withdraw-proposal"} <= asyncio.run(names())
    with auth_db.writing() as conn:
        conn.execute("UPDATE vault_rules SET role = 'write'")
    assert not {"list-proposals", "withdraw-proposal"} & asyncio.run(names())


def test_a_note_with_a_character_the_database_cannot_hold(
    admin: TestClient, member: Headers, vault: Path
) -> None:
    _write_note(vault, "a.md", "one\0two")
    answer = admin.put("/api/notes/a.md", content="clean", headers=member)
    assert answer.status_code == 422, answer.text
    assert "NUL" in answer.json()["detail"]


def test_a_revised_text_with_such_a_character_is_refused(
    admin: TestClient, member: Headers
) -> None:
    proposal = _propose(admin, member, "a.md", "clean")
    url = f"/api/proposals/{proposal['id']}"
    read = _read(admin, proposal, **member)
    answer = admin.put(
        url,
        json={"revision": 1, "version": read["current_version"], "text": "one\0two"},
        headers=member,
    )
    assert answer.status_code == 422, answer.text


def test_a_note_with_a_very_long_path_can_be_proposed_again(
    admin: TestClient, member: Headers
) -> None:
    # Longer than what PostgreSQL holds in an index, however well it packs.
    path = "/".join(hashlib.sha512(b"%d" % n).hexdigest() for n in range(28)) + ".md"
    assert _propose(admin, member, path, "one")["revision"] == 1
    assert _propose(admin, member, path, "two")["revision"] == 2
