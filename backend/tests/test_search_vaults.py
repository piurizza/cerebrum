"""`GET /api/search-vaults`: one search over several vaults."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cerebrum.search import hybrid
from tests.mcp_test_support import issue_test_access_token
from tests.test_vault_routes import sign_up_member


@pytest.fixture
def folders(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    """`default` has three notes with "apple", `work` two, `empty` none."""
    every = {"default": vault, "work": tmp_path / "work", "empty": tmp_path / "empty"}
    for name in ("work", "empty"):
        every[name].mkdir()
    for name, count in (("default", 3), ("work", 2)):
        for number in range(count):
            # The fewer other words, the better the hit.
            (every[name] / f"{name}{number}.md").write_text(
                "apple " + "filler " * 20 * number, encoding="utf-8"
            )
    (every["work"] / "sub").mkdir()
    (every["work"] / "sub/pear.md").write_text(
        "---\ntags: [fruit]\n---\npear", encoding="utf-8"
    )
    (every["empty"] / "x.md").write_text("nothing here", encoding="utf-8")
    monkeypatch.setenv(
        "CEREBRUM_VAULTS",
        json.dumps(
            [{"name": n, "path": str(every[n])} for n in ("work", "empty")],
        ),
    )
    return every


@pytest.fixture
def admin(folders: dict[str, Path], client: TestClient) -> TestClient:
    del folders
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _search(client: TestClient, vaults: str, **params: str | int) -> dict[str, Any]:
    response = client.get(
        "/api/search-vaults", params={"vault": vaults.split(), "q": "apple", **params}
    )
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def _found(answer: dict[str, Any]) -> list[str]:
    return [f"{hit['vault']}:{hit['path']}" for hit in answer["hits"]]


def test_the_hits_of_each_vault_take_turns(admin: TestClient) -> None:
    answer = _search(admin, "work empty default")

    assert _found(answer) == [
        "work:work0.md",
        "default:default0.md",
        "work:work1.md",
        "default:default1.md",
        "default:default2.md",
    ]
    assert answer["vaults"] == [
        {"name": name, "mode": "keyword", "meaning_skipped": None, "corrected": None}
        for name in ("work", "empty", "default")
    ]


def test_a_hit_is_what_the_search_of_its_vault_gives(admin: TestClient) -> None:
    alone = admin.get("/api/v/work/search", params={"q": "apple"}).json()

    hits = _search(admin, "default work")["hits"]

    assert [hit for hit in hits if hit.pop("vault") == "work"] == alone
    assert "apple" in alone[0]["snippet"]


def test_the_limit_is_for_all_of_them(admin: TestClient) -> None:
    assert _found(_search(admin, "default work", limit=3)) == [
        "default:default0.md",
        "work:work0.md",
        "default:default1.md",
    ]


def test_a_vault_named_twice_is_searched_once(admin: TestClient) -> None:
    answer = _search(admin, "work work")

    assert _found(answer) == ["work:work0.md", "work:work1.md"]
    assert len(answer["vaults"]) == 1


def test_it_takes_the_filters_and_the_tags_of_a_search(admin: TestClient) -> None:
    assert _found(_search(admin, "default work", folder="sub", q="pear")) == [
        "work:sub/pear.md"
    ]
    assert not _found(
        _search(admin, "default work", changed_since="2999-01-01T00:00:00Z")
    )
    tags = _search(admin, "default work", q="#fruit")
    assert _found(tags) == ["work:sub/pear.md"]
    assert tags["vaults"][0]["mode"] is None


def test_it_says_where_meaning_was_skipped(admin: TestClient) -> None:
    answer = _search(admin, "default work", mode="meaning")

    assert len(_found(answer)) == 5
    assert all(vault["meaning_skipped"] for vault in answer["vaults"])
    assert {vault["mode"] for vault in answer["vaults"]} == {"keyword"}


@pytest.mark.parametrize("hidden", ["work", "nope"])
def test_one_vault_out_of_reach_fails_the_whole_call(
    admin: TestClient, hidden: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = sign_up_member(admin)

    def never(*_: object, **__: object) -> None:
        raise AssertionError("searched before every vault was checked")

    monkeypatch.setattr(hybrid, "answer", never)
    response = admin.get(
        "/api/search-vaults",
        params={"vault": ["default", hidden], "q": "apple"},
        headers=member,
    )

    assert response.status_code == 404
    assert response.json()["detail"] == f"Vault not found: {hidden}"


def test_a_vault_that_cannot_be_searched_now_is_not_left_out(
    admin: TestClient, folders: dict[str, Path]
) -> None:
    runtime = admin.app.state.vaults["work"]  # type: ignore[attr-defined]
    runtime.indexing = True
    ask = {"vault": ["default", "work"], "q": "apple"}
    building = admin.get("/api/search-vaults", params=ask)
    ask_more = {**ask, "vault": ["work", "nope"]}
    unknown = admin.get("/api/search-vaults", params=ask_more)
    runtime.indexing = False
    shutil.rmtree(folders["work"])
    missing = admin.get("/api/search-vaults", params=ask)

    assert (building.status_code, missing.status_code) == (503, 503)
    assert unknown.status_code == 404
    assert "still being indexed" in building.json()["detail"]
    assert "can't be read" in missing.json()["detail"]


@pytest.mark.parametrize(
    "query",
    ["q=apple", "vault=&q=a", "vault=work&limit=201", "vault=work&offset=5"],
)
def test_what_it_does_not_take_is_refused(admin: TestClient, query: str) -> None:
    assert admin.get(f"/api/search-vaults?{query}").status_code == 422


def test_it_needs_a_signed_in_caller(admin: TestClient) -> None:
    del admin.headers["Authorization"]
    assert admin.get("/api/search-vaults?vault=work&q=a").status_code == 401


def test_a_property_is_a_filter_in_every_vault_when_one_has_it(
    admin: TestClient, folders: dict[str, Path]
) -> None:
    del folders
    admin.put("/api/notes/o.md", content="---\nstatus: open\n---\napple")
    admin.put("/api/v/work/notes/door.md", content="open the apple's status")
    for query in ("status:open", "apple status:open"):
        answer = _search(admin, "work default", q=query)
        assert [hit["path"] for hit in answer["hits"]] == ["o.md"]


def test_a_replaced_note_is_last_whichever_vault_it_is_in(admin: TestClient) -> None:
    text = "---\nsuperseded_by: new.md\n---\napple"
    assert admin.put("/api/v/empty/notes/old.md", content=text).status_code == 200
    found = _found(_search(admin, "empty work default"))
    assert (found[-1], len(found)) == ("empty:old.md", 6)
    assert _found(_search(admin, "empty work", limit=1)) == ["work:work0.md"]
