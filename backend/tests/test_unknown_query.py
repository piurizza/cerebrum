"""A list route refuses a query parameter it doesn't take, instead of
answering as if it had been obeyed."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

_VAULT_ROUTES = [
    "/notes",
    "/note-problems",
    "/notes/a.md/backlinks",
    "/graph",
    "/search?q=x",
    "/tasks",
    "/tasks/done?since=2026-12-01",
]
_ROUTES = [
    *(f"/api{route}" for route in _VAULT_ROUTES),
    *(f"/api/v/default{route}" for route in _VAULT_ROUTES),
    "/api/activity",
    "/api/activity.csv",
]


def _with(url: str, query: str) -> str:
    return f"{url}{'&' if '?' in url else '?'}{query}"


@pytest.mark.parametrize("url", _ROUTES)
def test_an_unknown_parameter_is_refused_by_name(
    authenticated_client: TestClient, url: str
) -> None:
    assert authenticated_client.get(url).status_code == 200

    refused = authenticated_client.get(_with(url, "bogus=5"))

    assert refused.status_code == 422
    assert [(e["loc"], e["msg"]) for e in refused.json()["detail"]] == [
        (["query", "bogus"], "Unknown query parameter 'bogus'")
    ]


# What `frontend/src/api/client.ts` sends (`activityQuery`), and the
# filters scripts can add.
_FILTERS = (
    "vault=default&user_id=1"
    "&since=2026-12-01T00%3A00%3A00.000Z&until=2026-12-25T00%3A00%3A00.000Z"
    "&action=move&path=daily%2F"
)


@pytest.mark.parametrize(
    "url",
    [
        f"/api/activity?limit=50&cursor=9&{_FILTERS}",
        f"/api/activity.csv?{_FILTERS}",
        "/api/note-problems?limit=5",
    ],
)
def test_every_parameter_a_route_takes_is_accepted(
    authenticated_client: TestClient, url: str
) -> None:
    assert authenticated_client.get(url).status_code == 200


def test_a_vault_query_is_ignored_on_a_bare_route_only(
    authenticated_client: TestClient,
) -> None:
    assert authenticated_client.get("/api/notes?vault=x").status_code == 200
    assert authenticated_client.get("/api/v/default/notes?vault=x").status_code == 422


def test_an_unknown_vault_is_not_found_before_its_parameters_are_checked(
    authenticated_client: TestClient,
) -> None:
    assert authenticated_client.get("/api/v/nope/notes?bogus=1").status_code == 404
