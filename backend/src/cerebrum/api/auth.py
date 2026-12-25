from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from cerebrum.accounts.lifecycle import reset_password
from cerebrum.accounts.oidc_accounts import password_login_open
from cerebrum.accounts.service import (
    InvalidCredentialError,
    InvalidTokenError,
    PasswordRegistrationClosedError,
    TokenReuseDetectedError,
    User,
    UsernameTakenError,
    WeakPasswordError,
    authenticate,
    is_first_account,
    register_account,
)
from cerebrum.accounts.sessions import end_session, issue_session, refresh_session
from cerebrum.accounts.throttle import forget_account
from cerebrum.activity import record_admin_activity
from cerebrum.api.deps import get_auth_db, request_scheme, sign_in_origin
from cerebrum.api.errors import Refusal
from cerebrum.auth import Caller
from cerebrum.settings import get_settings

# No auth dependency on this router by design -- registration, login,
# refresh, and the login-methods lookup the login page makes first must be
# reachable by a caller who does not yet hold any valid access token
# (refresh authenticates via its own cookie, not a bearer credential).
# Mounted directly on `app` in main.py, not through `api_router`, so it can
# never accidentally pick up an auth-requiring dependency added to
# `api_router` later.
unauthenticated_router = APIRouter()


# Scoped to the refresh endpoint and what is under it (logout): the browser
# sends the cookie on no other request, the login request included. A
# response that clears it must name the same path, or the browser keeps it.
_REFRESH_COOKIE_PATH = "/api/auth/refresh"


# The cookie's name over HTTPS and over plain HTTP. Two names, because a browser
# keeps cookies by host and not by port or scheme: over HTTP it refuses to
# replace a cookie that has the Secure flag, and one Cerebrum is often used
# both ways. A browser takes a `__Secure-` name only with that flag.
_SECURE_COOKIE = "__Secure-refresh_token"
_PLAIN_COOKIE = "refresh_token"


def _is_secure(request: Request) -> bool:
    """`AUTH_COOKIE_SECURE`, or when it is unset whether the browser came in
    over HTTPS."""
    setting = get_settings().auth_cookie_secure
    return request_scheme(request) == "https" if setting is None else setting


def _sent_cookies(request: Request) -> list[tuple[str, str]]:
    """The names and values of the refresh cookies the browser sent, the one
    for how it came in now first."""
    names = [_SECURE_COOKIE, _PLAIN_COOKIE]
    if not _is_secure(request):
        names.reverse()
    return [(name, value) for name in names if (value := request.cookies.get(name))]


def _delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        key=name,
        path=_REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=name == _SECURE_COOKIE,
    )


def set_refresh_cookie(
    request: Request, response: Response, refresh_token: str
) -> None:
    """Shared by `login()`, `refresh()`, and `api/account.py`'s
    change-password route -- all hand the caller a fresh refresh token under
    identical cookie flags. A cookie of the other name goes, or it would be
    what the browser is signed in with the next time it comes in that way."""
    settings = get_settings()
    name = _SECURE_COOKIE if _is_secure(request) else _PLAIN_COOKIE
    if name == _SECURE_COOKIE:
        # Whether it was sent or not: a sign-in is not sent either. Over HTTP a
        # browser wouldn't let go of the other one.
        _delete_cookie(response, _PLAIN_COOKIE)
    elif _SECURE_COOKIE in request.cookies:
        _delete_cookie(response, _SECURE_COOKIE)
    response.set_cookie(
        key=name,
        value=refresh_token,
        httponly=True,
        samesite="strict",
        secure=name == _SECURE_COOKIE,
        path=_REFRESH_COOKIE_PATH,
        max_age=settings.auth_refresh_token_ttl_days * 24 * 60 * 60,
    )


class RegisterRequest(BaseModel):
    username: str
    password: str
    token: str


@unauthenticated_router.post("/register", response_model=User, status_code=201)
async def register(
    body: RegisterRequest, auth_db: sqlite3.Connection = Depends(get_auth_db)
) -> User:
    try:
        return await register_account(body.username, body.password, body.token, auth_db)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=400, detail="Invalid registration token"
        ) from exc
    except WeakPasswordError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UsernameTakenError as exc:
        raise Refusal(409, "Username already taken", "username_taken") from exc
    except PasswordRegistrationClosedError as exc:
        provider_name = get_settings().oidc_provider_name
        raise HTTPException(
            status_code=403,
            detail=f"Password registration is turned off; sign up with {provider_name}",
        ) from exc


class ResetPasswordRequest(BaseModel):
    # From an admin (`POST /api/accounts/{account_id}/password-reset`).
    token: str
    password: str


class ResetPasswordResponse(BaseModel):
    # To sign in with.
    username: str


@unauthenticated_router.post("/reset-password", response_model=ResetPasswordResponse)
async def reset_password_route(
    body: ResetPasswordRequest,
    request: Request,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> ResetPasswordResponse:
    """Set a new password with a link from an admin. It works once, and ends
    every session of the account."""
    try:
        user_id, username = await reset_password(body.token, body.password, auth_db)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=400,
            detail="This link is used up or too old. Ask an admin for a new one",
        ) from exc
    except WeakPasswordError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    forget_account(sign_in_origin(request), username)
    caller = Caller(str(user_id))
    record_admin_activity(auth_db, caller, "password-reset")
    return ResetPasswordResponse(username=username)


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str


@unauthenticated_router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> LoginResponse:
    try:
        # With `AUTH_PASSWORD_LOGIN` off, a linked non-admin's right
        # password is refused exactly like a wrong one (KTD11).
        user = await authenticate(
            body.username,
            body.password,
            auth_db,
            origin=sign_in_origin(request),
            password_login_open=lambda account: password_login_open(auth_db, account),
        )
    except InvalidCredentialError as exc:
        raise Refusal(401, "Invalid username or password", "wrong_password") from exc

    access_token, refresh_token = issue_session(user, auth_db)
    set_refresh_cookie(request, response, refresh_token)
    return LoginResponse(access_token=access_token)


@unauthenticated_router.post("/refresh", response_model=LoginResponse)
async def refresh(
    request: Request,
    response: Response,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> LoginResponse | JSONResponse:
    sent = _sent_cookies(request)
    if not sent:
        raise HTTPException(status_code=401, detail="Missing refresh token")

    # A browser used over HTTPS and HTTP can hold a cookie for each, and one
    # whose session ended must not keep the other from signing it in.
    for _, token in sent:
        try:
            access_token, new_refresh_token = refresh_session(token, auth_db)
        except (InvalidTokenError, TokenReuseDetectedError):
            continue
        set_refresh_cookie(request, response, new_refresh_token)
        return LoginResponse(access_token=access_token)

    # One generic message for both causes -- an unknown/expired token
    # and an already-rotated (stolen) one must not be distinguishable
    # to the caller, same rationale as `InvalidCredentialError` at
    # login.
    refused = JSONResponse(
        {"detail": "Invalid refresh token", "code": "not_signed_in"}, status_code=401
    )
    for name, _ in sent:
        _delete_cookie(refused, name)
    return refused


@unauthenticated_router.post("/refresh/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> None:
    """Ends the session this browser's refresh cookie belongs to and clears
    the cookie. 204 whatever the cookie holds, none at all included: either
    way there is no session left. An access token already handed out works
    until it expires, at most `AUTH_ACCESS_TOKEN_TTL_MINUTES` later."""
    # With no cookie there is nothing to clear either. The browser leaves it
    # out of a request another site makes (SameSite), and clearing it all the
    # same would let any site sign people out.
    for name in (_SECURE_COOKIE, _PLAIN_COOKIE):
        if refresh_token := request.cookies.get(name):
            end_session(refresh_token, auth_db)
            _delete_cookie(response, name)


class OidcMethod(BaseModel):
    provider_name: str


class AuthMethodsResponse(BaseModel):
    password_login: bool
    oidc: OidcMethod | None
    # No account exists yet: the register page must offer the setup-token
    # + password form for the first admin even when password login is off,
    # since that bootstrap is never done through the provider.
    setup_required: bool


@unauthenticated_router.get("/methods", response_model=AuthMethodsResponse)
async def auth_methods(
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> AuthMethodsResponse:
    """Which ways to sign in the login and register pages should offer.
    Unauthenticated, so it carries only what those pages show -- the
    provider's display name, never its issuer URL or client id."""
    settings = get_settings()
    return AuthMethodsResponse(
        password_login=settings.auth_password_login,
        oidc=(
            OidcMethod(provider_name=settings.oidc_provider_name)
            if settings.oidc_enabled
            else None
        ),
        setup_required=is_first_account(auth_db),
    )
