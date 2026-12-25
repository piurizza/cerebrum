from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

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
from cerebrum.api.deps import get_auth_db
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


def set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """Shared by `login()`, `refresh()`, and `api/account.py`'s
    change-password route -- all hand the caller a fresh refresh token under
    identical cookie flags."""
    settings = get_settings()
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        samesite="strict",
        secure=settings.auth_cookie_secure,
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
        raise HTTPException(status_code=409, detail="Username already taken") from exc
    except PasswordRegistrationClosedError as exc:
        provider_name = get_settings().oidc_provider_name
        raise HTTPException(
            status_code=403,
            detail=f"Password registration is turned off; sign up with {provider_name}",
        ) from exc


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str


@unauthenticated_router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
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
            password_login_open=lambda account: password_login_open(auth_db, account),
        )
    except InvalidCredentialError as exc:
        raise HTTPException(
            status_code=401, detail="Invalid username or password"
        ) from exc

    access_token, refresh_token = issue_session(user, auth_db)
    set_refresh_cookie(response, refresh_token)
    return LoginResponse(access_token=access_token)


@unauthenticated_router.post("/refresh", response_model=LoginResponse)
async def refresh(
    request: Request,
    response: Response,
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> LoginResponse:
    refresh_token = request.cookies.get("refresh_token")
    if refresh_token is None:
        raise HTTPException(status_code=401, detail="Missing refresh token")

    try:
        access_token, new_refresh_token = refresh_session(refresh_token, auth_db)
    except (InvalidTokenError, TokenReuseDetectedError) as exc:
        # One generic message for both causes -- an unknown/expired token
        # and an already-rotated (stolen) one must not be distinguishable
        # to the caller, same rationale as `InvalidCredentialError` at
        # login.
        raise HTTPException(status_code=401, detail="Invalid refresh token") from exc

    set_refresh_cookie(response, new_refresh_token)
    return LoginResponse(access_token=access_token)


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
    refresh_token = request.cookies.get("refresh_token")
    if refresh_token is None:
        # Nothing to clear either. The browser leaves the cookie out of a
        # request another site makes (SameSite), and clearing it all the same
        # would let any site sign people out.
        return
    end_session(refresh_token, auth_db)
    response.delete_cookie(
        key="refresh_token",
        path=_REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=get_settings().auth_cookie_secure,
    )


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
