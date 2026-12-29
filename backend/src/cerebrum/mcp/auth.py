from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass, field

import mcp.types as mt
import psycopg
from fastapi import FastAPI
from fastmcp.server.auth import AccessToken, TokenVerifier
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cerebrum.auth import (
    AuthenticationError,
    TokenRefusedError,
    verify_credential,
)
from cerebrum.auth_db import NO_DATABASE
from cerebrum.mcp.context import get_auth_db

logger = logging.getLogger(__name__)


@dataclass
class _Refusal:
    """Why one request's credential was refused, for the response to say.
    `verify_token()` returns nothing but "no", so it writes the reason in here,
    and `DiscoverabilityHintMiddleware`, which set it up before the request ran,
    reads it back when it rewrites the 401. Not a plain value, because the
    verifier may run in a copy of the request's context that the middleware never
    sees assigned to."""

    # An agent whose responsible person is deactivated (R27).
    reasons: list[str] = field(default_factory=list)
    # The credential couldn't be looked up, and may be a good one.
    no_database: bool = False


_refusal: ContextVar[_Refusal | None] = ContextVar("cerebrum_mcp_refusal", default=None)


class SharedFunctionTokenVerifier(TokenVerifier):
    """Adapts the shared, backend-wide `verify_credential()` (`cerebrum.auth`,
    KTD4/KTD10) to FastMCP's own `TokenVerifier` interface -- neither FastMCP nor
    the official SDK integrate with FastAPI's `Depends()` graph, so this
    bridges rather than reuses.

    MCP auth is unconditionally on: every `verify_token()` call runs real
    credential verification via `verify_credential()`, with no separate
    settings-driven gate deciding whether that check even runs. (An
    earlier unit had this class enforce a second, independent gate on top
    of `verify_credential()` -- rejecting every request outright while
    that gate was off, regardless of credential validity -- which a later
    unit retired once MCP auth was ready to be unconditionally on.)

    `app` is needed so `verify_credential()` can reach `app.state.auth_db`
    -- see `cerebrum.auth.verify_credential()`'s own docstring for why that
    parameter exists. Closed over the same way `mcp/notes_tools.py`/
    `mcp/graph_tools.py` reach `app.state.vaults` (KTD8), rather than
    being read from a request object FastMCP's `TokenVerifier` interface
    doesn't give this method access to.
    """

    def __init__(self, *, app: FastAPI) -> None:
        super().__init__()
        self._app = app

    async def verify_token(self, token: str) -> AccessToken | None:
        """The verified `Caller` as FastMCP's `AccessToken`: the account
        as `client_id`, the API token's id and whether it is read-only as
        claims (KTD3), which `mcp/context.py`'s `current_caller` reads
        back."""
        try:
            caller = await verify_credential(token, get_auth_db(self._app))
            await self._app.state.follower.catch_up()
        except TokenRefusedError as exc:
            if refusal := _refusal.get():
                refusal.reasons.append(str(exc))
            return None
        except AuthenticationError:
            return None
        except psycopg.OperationalError as exc:
            # Raised on, FastMCP answers a bare 500 before any handler of ours.
            refusal = _refusal.get()
            if refusal is None:
                raise
            logger.error("The database doesn't answer", exc_info=exc)
            refusal.no_database = True
            return None
        return AccessToken(
            token=token,
            client_id=caller.user_id,
            scopes=[],
            claims={
                "token_id": caller.token_id,
                "read_only": caller.read_only,
                "vaults": None if caller.vaults is None else sorted(caller.vaults),
                "expires": caller.expires,
            },
        )


# The plaintext appended to FastMCP's own invalid-token error description
# (R9). Deliberately generic about *how* to reach the settings page -- this
# module has no request/Host context to build an absolute URL from, and a
# relative path is meaningless to a non-browser MCP client anyway.
_DISCOVERABILITY_HINT = (
    " Generate a personal API token from Cerebrum's settings page in your "
    "browser and use it as this client's bearer token."
)


class DiscoverabilityHintMiddleware:
    """Wraps the FastMCP ASGI app to append R9's discoverability hint to its
    invalid-token 401 response.

    This can't be done inside `SharedFunctionTokenVerifier` above:
    `verify_token()`'s return value carries no message channel, and reading
    the installed fastmcp 4.2 middleware source directly
    (`fastmcp/server/auth/middleware.py`'s `RequireAuthMiddleware.
    _send_auth_error()`) confirms it unconditionally *overwrites* the
    description for every `invalid_token` 401 with its own hardcoded,
    OAuth-reconnect-flow message ("clear authentication tokens in your MCP
    client and reconnect... obtain new tokens") -- wrong advice for this
    app, which has no such flow, and there is no supported extension point
    to override it. This wrapper is the only way to reach the response an
    MCP client actually receives.

    Scoped narrowly to the one case FastMCP's own source shows sends a
    single, non-streamed, buffer-safe JSON body: a *presented* credential
    that failed verification (`error == "invalid_token"`). The other 401
    case -- no `Authorization` header at all -- is left untouched:
    `_send_missing_auth()` sends an empty body by design, since RFC 6750
    §3.1 says "If the request lacks any authentication information, the
    error attribute SHOULD NOT be included" for that case; adding hint text
    there would violate the spec real MCP clients rely on for OAuth
    discovery. This narrowing is exactly what the plan's own
    deferred-to-implementation note anticipated ("pick whichever the
    library actually supports and adjust R9's implementation accordingly
    without changing its intent") -- R9's intent is satisfied for the case
    that already carries a message today, not silently dropped.

    While the database is away, a credential can't be checked: that answers the
    503 of the REST API here, not a 401 that would tell an agent to give up.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    @property
    def routes(self) -> list[object]:
        """Transparent passthrough to the wrapped app's `routes` --
        `test_mcp_auth.py`'s route-enumeration test (and any future
        route-table introspection) walks `Mount.app.routes` directly, and
        this wrapper must not become an opaque node that breaks that walk
        just by sitting in front of the real ASGI app."""
        return getattr(self._app, "routes", [])

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        deferred_start: Message | None = None
        refusal = _Refusal()
        _refusal.set(refusal)

        async def capturing_send(message: Message) -> None:
            nonlocal deferred_start
            if message["type"] == "http.response.start":
                if message["status"] == 401:
                    # Hold this back -- whether to rewrite depends on the
                    # body, which arrives in the next message.
                    deferred_start = message
                    return
                await send(message)
                return
            if message["type"] == "http.response.body" and deferred_start is not None:
                start, deferred_start = deferred_start, None
                if refusal.no_database:
                    # An MCP client passes on only an error of its own protocol.
                    error = {"code": mt.INTERNAL_ERROR, "message": NO_DATABASE}
                    answer = JSONResponse(
                        {"jsonrpc": "2.0", "id": None, "error": error}, status_code=503
                    )
                    await answer(scope, receive, send)
                    return
                new_start, new_body = _rewrite_invalid_token_response(
                    start, message, refusal.reasons
                )
                await send(new_start)
                await send(new_body)
                return
            await send(message)

        await self._app(scope, receive, capturing_send)


def _rewrite_invalid_token_response(
    start: Message, body_message: Message, reasons: list[str]
) -> tuple[Message, Message]:
    """Append the discoverability hint to `body_message` when it's the
    `invalid_token` shape `_send_auth_error()` sends; otherwise return
    `start`/`body_message` unchanged (e.g. the empty-body missing-auth
    case, or a shape from a future FastMCP version this wasn't written
    against). A refusal that has a reason to give (`reasons`) names it
    instead of the hint, which tells a person to generate a token and is no
    use to an agent whose responsible person is gone."""
    body = body_message.get("body", b"")
    try:
        payload = json.loads(body) if body else None
    except ValueError:
        payload = None

    if not isinstance(payload, dict) or payload.get("error") != "invalid_token":
        return start, body_message

    description = str(payload.get("error_description", ""))
    if reasons:
        # An agent's token was refused for a reason only an admin can fix;
        # the hint to generate a personal token is not for an agent.
        reason = reasons[0].rstrip()
        stop = "" if reason.endswith((".", "!", "?")) else "."
        payload["error_description"] = f"{description} {reason}{stop}"
    else:
        payload["error_description"] = description + _DISCOVERABILITY_HINT
    new_body = json.dumps(payload).encode()
    headers = [
        (name, value)
        for name, value in start["headers"]
        if name.lower() != b"content-length"
    ]
    headers.append((b"content-length", str(len(new_body)).encode()))
    new_start: Message = {**start, "headers": headers}
    new_body_message: Message = {**body_message, "body": new_body}
    return new_start, new_body_message
