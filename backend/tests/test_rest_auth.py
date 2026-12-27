from __future__ import annotations

import re

from fastapi.testclient import TestClient

from cerebrum.api.deps import READ_ONLY_TOKEN_REFUSED
from cerebrum.api.history import HISTORY_NEEDS_WRITE
from cerebrum.api.trash import TRASH_NEEDS_WRITE
from cerebrum.auth_db import AccountsStore
from tests.mcp_test_support import issue_test_access_token
from tests.route_test_support import iter_routes

# The 8 REST routes that must stay reachable with no `Authorization`
# header at all -- every other route included into `api_router` picks up
# `get_caller` as a default dependency (see router.py) and must
# reject both a missing and a wrong bearer credential. The two OpenID
# Connect routes answer 404 here, with no provider configured; they are
# exercised against the fake provider in `test_oidc_routes.py`.
_EXEMPT_ROUTES = {
    ("GET", "/api/health"),
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/reset-password"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/refresh/logout"),
    ("GET", "/api/auth/methods"),
    ("POST", "/api/auth/oidc/start"),
    ("GET", "/api/auth/oidc/callback"),
}

_PATH_PARAM = re.compile(r"\{[^/}]+\}")

# The routes a read-only token may not even read (KTD4): the caller's own
# tokens and account, the admin routes and a vault's access settings. Every
# other GET only reads notes or vault metadata.
_CLOSED_TO_READ_ONLY = (
    "/api/tokens",
    "/api/account/",
    "/api/accounts",
    "/api/account-directory",
    "/api/invites",
    "/api/vault-rules",
    "/api/instance-settings",
    "/api/activity",
    "/api/status",
    "/api/vaults/removed",
    "/api/vaults/{vault}/rules",
    "/api/vaults/{vault}/group-rules",
    "/api/vaults/{vault}/emergency-access",
    "/api/vaults/{vault}/policy",
)

_SETUP_TOKEN = "y" * 32
_PASSWORD = "correct horse battery staple"


def _concrete_path(path: str) -> str:
    """Substitute a placeholder value into any path-parameter segment
    (e.g. `{path:path}`) so a request reaches the route's own dependency
    graph -- and therefore `get_caller` -- instead of 404ing on
    an unresolved template. `{vault}` gets the main vault's name, so the
    vault-addressed copies of the routes name a vault that exists.
    REST-specific, unlike `route_test_support.iter_routes()` itself, which
    knows nothing about path parameters."""
    return _PATH_PARAM.sub("placeholder", path.replace("{vault}", "default"))


def _rest_routes(client: TestClient) -> list[tuple[str, str]]:
    """The actual mounted REST route table, walked fresh off the
    fully-assembled app (not a hand-maintained list) -- so a future route
    that forgets auth is caught structurally. Restricted to `/api/*`
    paths, excluding the `/api/mcp` mount: that mount carries a JSON-RPC
    protocol authenticated through a completely different mechanism
    (`SharedFunctionTokenVerifier`, exercised by `test_mcp_auth.py`'s own
    route-enumeration test), not `api_router`'s `get_caller`
    dependency, so a plain REST-style request against it wouldn't
    exercise anything this test cares about. FastAPI's own `/docs`,
    `/openapi.json`, etc. are excluded the same way (they don't start
    with `/api/`).
    """
    return [
        (method, path)
        for method, path in iter_routes(client.app.routes)
        if path.startswith("/api/") and not path.startswith("/api/mcp")
    ]


def test_every_non_exempt_rest_route_rejects_missing_and_wrong_credential(
    client: TestClient,
) -> None:
    routes = _rest_routes(client)
    assert routes, "expected at least one REST route on the app"
    protected_routes = [route for route in routes if route not in _EXEMPT_ROUTES]
    assert protected_routes, "expected at least one protected REST route"

    for method, path in protected_routes:
        concrete_path = _concrete_path(path)

        no_credential_response = client.request(method, concrete_path)
        assert no_credential_response.status_code == 401, (
            f"{method} {concrete_path} did not reject a request with no credential"
        )

        wrong_credential_response = client.request(
            method, concrete_path, headers={"Authorization": "Bearer garbage"}
        )
        assert wrong_credential_response.status_code == 401, (
            f"{method} {concrete_path} did not reject a request with a wrong credential"
        )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _api_token(client: TestClient, session: str, *, read_only: bool) -> str:
    response = client.post(
        "/api/tokens",
        json={"name": "walker", "read_only": read_only},
        headers=_bearer(session),
    )
    assert response.status_code == 201, response.text
    return str(response.json()["token"])


def _protected_routes(client: TestClient) -> list[tuple[str, str]]:
    return [route for route in _rest_routes(client) if route not in _EXEMPT_ROUTES]


def test_a_read_only_token_reaches_only_note_reads_on_every_route(
    client: TestClient,
) -> None:
    """R8 and KTD4, walked over the real route table with an admin's
    read-only token: every method but GET is refused, but for the one read
    that is a POST, and so is every GET
    on tokens, the account and the admin routes. Every other GET reaches
    its route, but for the trash and the history, which need write access."""
    session = issue_test_access_token(client)
    headers = _bearer(_api_token(client, session, read_only=True))

    for method, path in _protected_routes(client):
        concrete_path = _concrete_path(path)
        response = client.request(method, concrete_path, headers=headers)
        if (method, path) == ("POST", "/api/recall"):
            assert response.status_code == 422  # it had no body
        elif method != "GET" or path.startswith(_CLOSED_TO_READ_ONLY):
            assert response.status_code == 403, f"{method} {concrete_path}"
            assert response.json()["detail"] == READ_ONLY_TOKEN_REFUSED
        elif path.endswith(("/history", "/history/{version}", "/deleted-notes")):
            assert response.json()["detail"] == HISTORY_NEEDS_WRITE
        elif path.endswith("/trash"):
            assert response.json()["detail"] == TRASH_NEEDS_WRITE
        else:
            assert response.status_code not in (401, 403), (
                f"{method} {concrete_path} refused a read-only token's read"
            )


def test_a_full_token_and_a_session_answer_every_route_alike(
    client: TestClient,
) -> None:
    session = issue_test_access_token(client)
    full_token = _api_token(client, session, read_only=False)

    for method, path in _protected_routes(client):
        concrete_path = _concrete_path(path)
        by_session = client.request(method, concrete_path, headers=_bearer(session))
        by_token = client.request(method, concrete_path, headers=_bearer(full_token))
        assert by_session.status_code == by_token.status_code, (
            f"{method} {concrete_path}"
        )
        assert by_session.status_code not in (401, 403), f"{method} {concrete_path}"


def test_both_copies_of_the_vault_routes_are_walked(client: TestClient) -> None:
    routes = _rest_routes(client)
    assert ("GET", "/api/notes") in routes
    assert ("GET", "/api/v/{vault}/notes") in routes


def test_unknown_vault_without_a_credential_is_401_not_404(
    client: TestClient,
) -> None:
    # The router-level auth dependency runs before the vault is resolved,
    # so an unsigned caller learns nothing about which vaults exist.
    for method, path in [
        ("GET", "/api/v/placeholder/notes"),
        ("PUT", "/api/v/placeholder/notes/a.md"),
        ("GET", "/api/v/placeholder/vault-settings"),
    ]:
        response = client.request(method, path)
        assert response.status_code == 401, f"{method} {path}"


def test_health_reachable_with_no_credential(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code != 401


def test_register_reachable_with_no_credential(client: TestClient) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "username": "rest-auth-test",
            "password": _PASSWORD,
            "token": _SETUP_TOKEN,
        },
    )
    assert response.status_code != 401


def test_login_reachable_with_no_credential(client: TestClient) -> None:
    client.post(
        "/api/auth/register",
        json={
            "username": "rest-auth-test",
            "password": _PASSWORD,
            "token": _SETUP_TOKEN,
        },
    )

    response = client.post(
        "/api/auth/login", json={"username": "rest-auth-test", "password": _PASSWORD}
    )
    assert response.status_code != 401


def test_refresh_reachable_with_no_authorization_header(client: TestClient) -> None:
    """`refresh()` authenticates via its own `refresh_token` cookie, never
    a bearer credential (see `api/auth.py`) -- confirmed here by logging
    in first (which leaves a valid refresh cookie in `client`'s cookie
    jar, set automatically by `TestClient`) and then calling `refresh()`
    with deliberately no `Authorization` header, getting a normal
    (non-401) response rather than being rejected for "missing" auth."""
    client.post(
        "/api/auth/register",
        json={
            "username": "rest-auth-test",
            "password": _PASSWORD,
            "token": _SETUP_TOKEN,
        },
    )
    client.post(
        "/api/auth/login", json={"username": "rest-auth-test", "password": _PASSWORD}
    )

    response = client.post("/api/auth/refresh")
    assert response.status_code != 401


def test_valid_access_token_reaches_a_real_protected_route(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.get("/api/notes")
    assert response.status_code == 200


def test_deactivated_accounts_token_rejected_on_next_rest_request(
    client: TestClient,
) -> None:
    token = issue_test_access_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/notes", headers=headers).status_code == 200

    auth_db: AccountsStore = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute("UPDATE users SET is_active = false")

    response = client.get("/api/notes", headers=headers)
    assert response.status_code == 401
