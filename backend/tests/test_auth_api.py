from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import httpx2 as httpx
import jwt
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from cerebrum.accounts.service import NO_PASSWORD_HASH
from cerebrum.auth_db import AccountsStore
from cerebrum.settings import get_settings
from tests.accounts_sql import run
from tests.mcp_test_support import issue_test_access_token

# Matches conftest.py's `client` fixture, which sets AUTH_SETUP_TOKEN to
# this exact value before constructing the app.
_SETUP_TOKEN = "y" * 32
_PASSWORD = "correct horse battery staple"

# A second `PasswordHasher` instance purely for test setup (inserting a
# second account directly, bypassing `/api/auth/register`'s invite-token
# requirement -- invite generation isn't wired up until a later unit) --
# not the same singleton `accounts/service.py` uses internally, but
# functionally identical since `PasswordHasher()` is stateless config.
_password_hasher = PasswordHasher()


def _insert_user(
    client: TestClient, username: str, password: str, *, is_active: bool = True
) -> None:
    auth_db: AccountsStore = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute(
            """
            INSERT INTO users (username, password_hash, is_admin, is_active, created_at)
            VALUES (%s, %s, false, %s, %s)
            """,
            (
                username,
                _password_hasher.hash(password),
                is_active,
                datetime.now(UTC).isoformat(),
            ),
        )


def _insert_user_with_hash(
    client: TestClient, username: str, password_hash: str
) -> None:
    """Insert an account whose `password_hash` is stored verbatim -- for the
    password-less sentinel and for a corrupt value no hasher would produce."""
    auth_db: AccountsStore = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute(
            """
            INSERT INTO users (username, password_hash, is_admin, is_active, created_at)
            VALUES (%s, %s, false, true, %s)
            """,
            (username, password_hash, datetime.now(UTC).isoformat()),
        )


def test_register_first_account_with_valid_setup_token_succeeds(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "correct horse battery",
            "token": _SETUP_TOKEN,
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "alice"
    assert body["is_admin"] is True


def test_register_with_invalid_token_returns_4xx(client: TestClient) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "correct horse battery",
            "token": "wrong-token",
        },
    )

    assert 400 <= response.status_code < 500


def test_register_route_reachable_without_authorization_header(
    client: TestClient,
) -> None:
    # No `Authorization` header is set anywhere in this request -- the
    # route lives on `unauthenticated_router` (mounted directly on `app`,
    # outside `api_router`), so it must never 401/403 for lacking one.
    response = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "correct horse battery",
            "token": _SETUP_TOKEN,
        },
    )

    assert response.status_code not in (401, 403)


def test_login_with_correct_credentials_returns_token_and_refresh_cookie(
    client: TestClient,
) -> None:
    client.post(
        "/api/auth/register",
        json={"username": "alice", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )

    response = client.post(
        "/api/auth/login", json={"username": "alice", "password": _PASSWORD}
    )

    assert response.status_code == 200
    assert response.json()["access_token"]

    # `response.cookies` doesn't expose flags like HttpOnly/SameSite/Path
    # -- inspect the raw `Set-Cookie` header for those instead.
    set_cookie_header = response.headers["set-cookie"].lower()
    assert "refresh_token=" in set_cookie_header
    assert "httponly" in set_cookie_header
    assert "samesite=strict" in set_cookie_header
    assert "path=/api/auth/refresh" in set_cookie_header
    assert "secure" not in set_cookie_header


def test_wrong_password_and_nonexistent_username_return_identical_401(
    client: TestClient,
) -> None:
    client.post(
        "/api/auth/register",
        json={"username": "bob", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )

    wrong_password_response = client.post(
        "/api/auth/login",
        json={"username": "bob", "password": "totally wrong password"},
    )
    nonexistent_response = client.post(
        "/api/auth/login", json={"username": "no-such-user", "password": _PASSWORD}
    )

    assert wrong_password_response.status_code == 401
    assert nonexistent_response.status_code == 401
    assert wrong_password_response.json() == nonexistent_response.json()


def test_login_for_deactivated_account_fails_like_wrong_credentials(
    client: TestClient,
) -> None:
    _insert_user(client, "carol", _PASSWORD, is_active=False)

    deactivated_response = client.post(
        "/api/auth/login", json={"username": "carol", "password": _PASSWORD}
    )
    baseline_response = client.post(
        "/api/auth/login", json={"username": "carol", "password": "wrong password"}
    )

    assert deactivated_response.status_code == 401
    assert deactivated_response.json() == baseline_response.json()


def test_access_token_is_valid_jwt_with_expected_ttl_and_no_is_admin_claim(
    client: TestClient,
) -> None:
    client.post(
        "/api/auth/register",
        json={"username": "dave", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )
    login_response = client.post(
        "/api/auth/login", json={"username": "dave", "password": _PASSWORD}
    )
    access_token = login_response.json()["access_token"]

    settings = get_settings()
    payload = jwt.decode(
        access_token,
        settings.auth_jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"verify_aud": False},
    )

    assert "is_admin" not in payload
    expected_exp = datetime.now(UTC) + timedelta(
        minutes=settings.auth_access_token_ttl_minutes
    )
    actual_exp = datetime.fromtimestamp(payload["exp"], tz=UTC)
    assert abs((actual_exp - expected_exp).total_seconds()) < 5


def test_login_route_reachable_without_authorization_header(
    client: TestClient,
) -> None:
    client.post(
        "/api/auth/register",
        json={"username": "erin", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )

    # No `Authorization` header is set anywhere in this request -- login
    # lives on `unauthenticated_router`, and it would be self-defeating for
    # the endpoint that issues the credential to require one.
    response = client.post(
        "/api/auth/login", json={"username": "erin", "password": _PASSWORD}
    )

    assert response.status_code not in (401, 403)


def test_login_timing_for_nonexistent_username_and_wrong_password_is_comparable(
    client: TestClient,
) -> None:
    """Loose bound, not a strict timing guarantee -- just proving the
    dummy-hash timing-parity path (`accounts/service.py`'s
    `_DUMMY_PASSWORD_HASH`) actually executes for a nonexistent username,
    rather than being flaky under CI jitter."""
    client.post(
        "/api/auth/register",
        json={"username": "frank", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )

    start = time.monotonic()
    client.post(
        "/api/auth/login",
        json={"username": "no-such-user-at-all", "password": _PASSWORD},
    )
    nonexistent_duration = time.monotonic() - start

    start = time.monotonic()
    client.post(
        "/api/auth/login",
        json={"username": "frank", "password": "totally wrong password"},
    )
    wrong_password_duration = time.monotonic() - start

    slower = max(nonexistent_duration, wrong_password_duration)
    faster = max(min(nonexistent_duration, wrong_password_duration), 1e-6)
    assert slower / faster < 3


def test_wrong_passwords_answer_429_with_how_long_to_wait(client: TestClient) -> None:
    client.post(
        "/api/auth/register",
        json={"username": "grace", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )
    for _ in range(5):
        assert _login(client, "grace", "wrong password") == 401

    refused = client.post(
        "/api/auth/login", json={"username": "grace", "password": _PASSWORD}
    )
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == "5"
    assert refused.json()["detail"] == (
        "Too many wrong passwords. Try again in 5 seconds."
    )
    elsewhere = client.post(
        "/api/auth/login",
        json={"username": "grace", "password": _PASSWORD},
        headers={"X-Real-IP": "192.0.2.7"},
    )
    assert elsewhere.status_code == 200


def _register_and_login(client: TestClient, username: str) -> None:
    client.post(
        "/api/auth/register",
        json={"username": username, "password": _PASSWORD, "token": _SETUP_TOKEN},
    )
    login_response = client.post(
        "/api/auth/login", json={"username": username, "password": _PASSWORD}
    )
    assert login_response.status_code == 200
    # `TestClient` persists cookies across requests on the same instance
    # (it wraps a `requests`-style session), so the `refresh_token` cookie
    # set by `/login` above is already attached for subsequent calls.


def test_refresh_with_valid_cookie_returns_new_access_token_and_rotates_cookie(
    client: TestClient,
) -> None:
    _register_and_login(client, "julia")
    old_refresh_cookie = client.cookies.get("refresh_token")

    response = client.post("/api/auth/refresh")

    assert response.status_code == 200
    assert response.json()["access_token"]
    set_cookie_header = response.headers["set-cookie"].lower()
    assert "refresh_token=" in set_cookie_header
    assert "httponly" in set_cookie_header
    assert "samesite=strict" in set_cookie_header
    assert "path=/api/auth/refresh" in set_cookie_header
    assert client.cookies.get("refresh_token") != old_refresh_cookie


def test_refresh_rotated_access_token_is_a_valid_jwt_for_the_same_user(
    client: TestClient,
) -> None:
    _register_and_login(client, "kevin")

    response = client.post("/api/auth/refresh")

    settings = get_settings()
    payload = jwt.decode(
        response.json()["access_token"],
        settings.auth_jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"verify_aud": False},
    )
    assert "sub" in payload


def test_refresh_with_no_cookie_present_returns_401_not_500(
    client: TestClient,
) -> None:
    response = client.post("/api/auth/refresh")

    assert response.status_code == 401


def test_refresh_with_reused_old_cookie_returns_401(client: TestClient) -> None:
    _register_and_login(client, "laura")
    old_refresh_cookie = client.cookies.get("refresh_token")

    first_response = client.post("/api/auth/refresh")
    assert first_response.status_code == 200

    # Present the now-rotated-away original token again by setting it
    # directly on the client's cookie jar, overriding the already-rotated
    # value the successful refresh above just stored there.
    client.cookies.set("refresh_token", old_refresh_cookie)
    reuse_response = client.post("/api/auth/refresh")

    assert reuse_response.status_code == 401


def test_refresh_with_garbage_cookie_value_returns_401(client: TestClient) -> None:
    client.cookies.set("refresh_token", "not-a-real-token")

    response = client.post("/api/auth/refresh")

    assert response.status_code == 401


def test_refresh_route_reachable_without_authorization_header(
    client: TestClient,
) -> None:
    _register_and_login(client, "mallory")

    # No `Authorization` header is set anywhere in this request -- refresh
    # lives on `unauthenticated_router` and authenticates via its own
    # cookie, not a bearer credential.
    response = client.post("/api/auth/refresh")

    assert response.status_code not in (401, 403)


def test_login_for_password_less_account_returns_generic_401(
    client: TestClient,
) -> None:
    _insert_user_with_hash(client, "jules", NO_PASSWORD_HASH)

    response = client.post(
        "/api/auth/login", json={"username": "jules", "password": _PASSWORD}
    )
    baseline = client.post(
        "/api/auth/login", json={"username": "no-such-user", "password": _PASSWORD}
    )

    assert response.status_code == 401
    assert response.json() == baseline.json()


@pytest.mark.parametrize(
    "corrupt_hash",
    [
        "not-a-hash",
        "",
        "$argon2id$v=19$m=65536,t=3,p=4$truncated",
    ],
)
def test_login_for_account_with_corrupt_hash_returns_401_not_500(
    client: TestClient, corrupt_hash: str
) -> None:
    _insert_user_with_hash(client, "kim", corrupt_hash)

    response = client.post(
        "/api/auth/login", json={"username": "kim", "password": _PASSWORD}
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password"


# --- GET /api/auth/methods ---------------------------------------------------

_OIDC_ISSUER = "https://idp.example/realms/home"
_OIDC_CLIENT_ID = "cerebrum-client-id"


def _configure_oidc(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    """Turn the provider on for a `client` that already exists. The routes
    read `get_settings()` per request, so clearing its cache is enough; the
    `client` fixture clears it again on teardown."""
    monkeypatch.setenv("OIDC_ISSUER", _OIDC_ISSUER)
    monkeypatch.setenv("OIDC_CLIENT_ID", _OIDC_CLIENT_ID)
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "client-secret-value")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def test_auth_methods_without_a_provider_offers_password_only(
    client: TestClient,
) -> None:
    response = client.get("/api/auth/methods")

    assert response.status_code == 200
    assert response.json() == {
        "password_login": True,
        "oidc": None,
        "setup_required": True,
    }


def test_auth_methods_with_a_provider_names_it_without_leaking_its_config(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_oidc(monkeypatch, OIDC_PROVIDER_NAME="Authentik")

    response = client.get("/api/auth/methods")

    assert response.status_code == 200
    assert response.json() == {
        "password_login": True,
        "oidc": {"provider_name": "Authentik"},
        "setup_required": True,
    }
    assert _OIDC_ISSUER not in response.text
    assert "idp.example" not in response.text
    assert _OIDC_CLIENT_ID not in response.text
    assert "client-secret-value" not in response.text


def test_auth_methods_reports_password_login_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_oidc(monkeypatch, AUTH_PASSWORD_LOGIN="false")

    response = client.get("/api/auth/methods")

    assert response.json() == {
        "password_login": False,
        "oidc": {"provider_name": "SSO"},
        "setup_required": True,
    }


def test_auth_methods_stops_asking_for_setup_once_an_account_exists(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The register page keeps the first-admin password form only while no
    account exists, even with password login off."""
    _configure_oidc(monkeypatch, AUTH_PASSWORD_LOGIN="false")
    issue_test_access_token(client, "root", _PASSWORD)

    response = client.get("/api/auth/methods")

    assert response.json()["setup_required"] is False


# --- AUTH_PASSWORD_LOGIN=false ------------------------------------------------


def _switch_password_login_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_oidc(monkeypatch, AUTH_PASSWORD_LOGIN="false")


def _link(client: TestClient, username: str, subject: str) -> None:
    auth_db: AccountsStore = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute(
            """
            INSERT INTO oidc_identities (issuer, subject, user_id, created_at)
            SELECT %s, %s, id, %s FROM users WHERE username = %s
            """,
            (_OIDC_ISSUER, subject, datetime.now(UTC).isoformat(), username),
        )


def _login(client: TestClient, username: str, password: str = _PASSWORD) -> int:
    return client.post(
        "/api/auth/login", json={"username": username, "password": password}
    ).status_code


def test_password_switch_off_admin_still_signs_in_with_a_password(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    issue_test_access_token(client, "root", _PASSWORD)
    _link(client, "root", "root-subject")
    _switch_password_login_off(monkeypatch)

    assert _login(client, "root") == 200


def test_password_switch_off_linked_non_admin_is_refused_like_a_wrong_password(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _insert_user(client, "lena", _PASSWORD)
    _link(client, "lena", "lena-subject")
    _switch_password_login_off(monkeypatch)
    assert _login(client, "lena", "wrong password") == 401

    refused = client.post(
        "/api/auth/login", json={"username": "lena", "password": _PASSWORD}
    )
    wrong = client.post(
        "/api/auth/login", json={"username": "lena", "password": "wrong password"}
    )

    assert refused.status_code == 401
    assert refused.json() == wrong.json()
    assert refused.json()["detail"] == "Invalid username or password"
    assert "refresh_token" not in refused.cookies
    # Nor does it forgive the wrong passwords, which would tell them apart.
    for _ in range(2):
        assert _login(client, "lena") == 401
    assert _login(client, "lena") == 429


def test_password_switch_off_unlinked_non_admin_signs_in_until_linked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _insert_user(client, "milo", _PASSWORD)
    _switch_password_login_off(monkeypatch)

    assert _login(client, "milo") == 200

    _link(client, "milo", "milo-subject")
    assert _login(client, "milo") == 401


def test_password_switch_off_ignores_a_link_from_another_issuer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _insert_user(client, "nico", _PASSWORD)
    auth_db: AccountsStore = client.app.state.auth_db
    with auth_db.writing() as conn:
        conn.execute(
            """
            INSERT INTO oidc_identities (issuer, subject, user_id, created_at)
            SELECT 'https://old-idp.test', 'nico-subject', id, %s FROM users
            WHERE username = 'nico'
            """,
            (datetime.now(UTC).isoformat(),),
        )
    _switch_password_login_off(monkeypatch)

    assert _login(client, "nico") == 200


def test_password_switch_off_refuses_invite_registration(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_token = issue_test_access_token(client, "root", _PASSWORD)
    invite = client.post(
        "/api/invites", headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert invite.status_code == 201, invite.text
    _configure_oidc(
        monkeypatch, AUTH_PASSWORD_LOGIN="false", OIDC_PROVIDER_NAME="Authentik"
    )

    response = client.post(
        "/api/auth/register",
        json={
            "username": "omar",
            "password": _PASSWORD,
            "token": invite.json()["token"],
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Password registration is turned off; sign up with Authentik"
    )
    auth_db: AccountsStore = client.app.state.auth_db
    assert (
        run(auth_db, "SELECT 1 FROM users WHERE username = 'omar'").fetchone() is None
    )


def test_password_switch_off_still_bootstraps_the_first_admin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch_password_login_off(monkeypatch)

    response = client.post(
        "/api/auth/register",
        json={"username": "root", "password": _PASSWORD, "token": _SETUP_TOKEN},
    )

    assert response.status_code == 201, response.text
    assert response.json()["is_admin"] is True
    assert _login(client, "root") == 200


def test_logout_ends_the_session_and_clears_the_cookie(client: TestClient) -> None:
    _register_and_login(client, "nina")
    cookie = client.cookies.get("refresh_token")

    response = client.post("/api/auth/refresh/logout")

    assert response.status_code == 204
    # The jar dropped it, which it does only when the path matches.
    assert client.cookies.get("refresh_token") is None
    client.cookies.set("refresh_token", cookie, path="/api/auth/refresh")
    assert client.post("/api/auth/refresh").status_code == 401


def test_logout_with_a_rotated_cookie_ends_the_tokens_after_it(
    client: TestClient,
) -> None:
    _register_and_login(client, "nina")
    old = client.cookies.get("refresh_token")
    client.post("/api/auth/refresh")
    current = client.cookies.get("refresh_token")

    client.cookies.clear()
    client.post("/api/auth/refresh/logout", headers={"Cookie": f"refresh_token={old}"})

    refreshed = client.post(
        "/api/auth/refresh", headers={"Cookie": f"refresh_token={current}"}
    )
    assert refreshed.status_code == 401


def test_logout_leaves_the_accounts_other_sessions(client: TestClient) -> None:
    _register_and_login(client, "nina")
    first = client.cookies.get("refresh_token")
    client.cookies.clear()
    client.post(
        "/api/auth/login",
        json={"username": "nina", "password": "correct horse battery staple"},
    )

    client.post("/api/auth/refresh/logout")

    refreshed = client.post(
        "/api/auth/refresh", headers={"Cookie": f"refresh_token={first}"}
    )
    assert refreshed.status_code == 200


@pytest.mark.parametrize("cookie", [None, "garbage"])
def test_logout_without_a_session_answers_204(
    client: TestClient, cookie: str | None
) -> None:
    if cookie is not None:
        client.cookies.set("refresh_token", cookie)

    response = client.post("/api/auth/refresh/logout")

    assert response.status_code == 204
    # Without the cookie, as from another site, none is cleared.
    assert ("set-cookie" in response.headers) == (cookie is not None)


_HTTPS = {"X-Forwarded-Proto": "https"}


def _cookies_set(response: httpx.Response) -> dict[str, str]:
    """The `Set-Cookie` headers by cookie name."""
    return {
        line.split("=", 1)[0]: line for line in response.headers.get_list("set-cookie")
    }


def test_the_session_cookie_is_https_only_for_who_comes_in_over_https(
    client: TestClient,
) -> None:
    issue_test_access_token(client, "root", _PASSWORD)
    body = {"username": "root", "password": _PASSWORD}
    client.cookies.clear()
    over_http = client.post("/api/auth/login", json=body)
    plain = client.cookies["refresh_token"]
    assert list(_cookies_set(over_http)) == ["refresh_token"]
    assert "Secure" not in over_http.headers["set-cookie"]

    # The next refresh, over HTTPS, moves the session to a Secure cookie of
    # another name and drops the plain one.
    client.cookies.clear()
    moved = client.post(
        "/api/auth/refresh",
        headers={**_HTTPS, "Cookie": f"refresh_token={plain}"},
    )
    assert moved.status_code == 200
    cookies = _cookies_set(moved)
    assert "Secure" in cookies["__Secure-refresh_token"]
    assert "Max-Age=0" in cookies["refresh_token"]


def test_a_dead_cookie_does_not_hide_a_good_one(client: TestClient) -> None:
    issue_test_access_token(client, "root", _PASSWORD)
    body = {"username": "root", "password": _PASSWORD}
    client.cookies.clear()
    plain = client.post("/api/auth/login", json=body).cookies["refresh_token"]
    client.cookies.clear()

    dead = "__Secure-refresh_token=dead"
    answer = client.post(
        "/api/auth/refresh",
        headers={**_HTTPS, "Cookie": f"{dead}; refresh_token={plain}"},
    )
    assert answer.status_code == 200
    assert "Max-Age=0" not in _cookies_set(answer)["__Secure-refresh_token"]

    client.cookies.clear()
    refused = client.post("/api/auth/refresh", headers={**_HTTPS, "Cookie": dead})
    assert refused.status_code == 401
    assert refused.json()["detail"] == "Invalid refresh token"
    assert "Max-Age=0" in _cookies_set(refused)["__Secure-refresh_token"]


def test_signing_in_over_https_drops_the_plain_cookie(client: TestClient) -> None:
    issue_test_access_token(client, "root", _PASSWORD)
    client.cookies.clear()
    login = client.post(
        "/api/auth/login",
        json={"username": "root", "password": _PASSWORD},
        headers=_HTTPS,
    )
    assert "Max-Age=0" in _cookies_set(login)["refresh_token"]


def test_both_cookies_end_at_logout(client: TestClient) -> None:
    issue_test_access_token(client, "root", _PASSWORD)
    body = {"username": "root", "password": _PASSWORD}
    client.cookies.clear()
    plain = client.post("/api/auth/login", json=body).cookies["refresh_token"]
    client.cookies.clear()
    secure = _cookies_set(client.post("/api/auth/login", json=body, headers=_HTTPS))[
        "__Secure-refresh_token"
    ].split(";")[0]
    client.cookies.clear()
    both = {"Cookie": f"refresh_token={plain}; {secure}"}
    left = client.post("/api/auth/refresh/logout", headers=both)
    assert set(_cookies_set(left)) == {"refresh_token", "__Secure-refresh_token"}
    for cookie in (f"refresh_token={plain}", secure):
        again = client.post("/api/auth/refresh", headers={"Cookie": cookie})
        assert again.status_code == 401


@pytest.mark.parametrize(("value", "secure"), [("true", True), ("false", False)])
def test_the_cookie_setting_beats_the_scheme(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, value: str, secure: bool
) -> None:
    monkeypatch.setenv("AUTH_COOKIE_SECURE", value)
    get_settings.cache_clear()
    issue_test_access_token(client, "root", _PASSWORD)
    login = client.post(
        "/api/auth/login",
        json={"username": "root", "password": _PASSWORD},
        headers={} if secure else _HTTPS,
    )
    assert ("Secure" in login.headers["set-cookie"]) is secure
