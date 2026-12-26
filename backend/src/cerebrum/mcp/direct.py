"""Tool calls answered without the MCP library's session machinery."""

from __future__ import annotations

import logging
from typing import Any

import mcp.types as mt
import pydantic_core
from fastmcp import FastMCP
from fastmcp.exceptions import DisabledError, FastMCPError, NotFoundError
from fastmcp.tools.base import ToolResult
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

# The library's own limit for a request.
_MAX_BODY_BYTES = 4 * 1024 * 1024
_CALL_KEYS = {"jsonrpc", "id", "method", "params"}
_PARAMS_KEYS = {"name", "arguments", "_meta"}


class DirectCalls:
    """Answers a plain `tools/call` itself and passes everything else on.

    The library starts a server task for each request, sends the call through three
    queues and checks the answer against the protocol's schema twice, which costs
    more than the tool does. It runs behind the library's authentication, and the
    call goes through the server's own middleware, as it would otherwise."""

    def __init__(self, app: ASGIApp, server: FastMCP) -> None:
        self._app = app
        self._server = server

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not _may_be_plain_call(scope):
            await self._app(scope, receive, send)
            return
        body = await Request(scope, receive).body()
        call = _plain_call(body)
        if call is None:
            await self._app(scope, _again(body, receive), send)
            return
        result = await self._answer(call["params"])
        answer = {"jsonrpc": "2.0", "id": call["id"], **result}
        response = Response(
            pydantic_core.to_json(answer), media_type="application/json"
        )
        await response(scope, receive, send)

    async def _answer(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params["name"]
        try:
            result = await self._server.call_tool(name, params.get("arguments") or {})
        except (DisabledError, NotFoundError):
            return _refused(f"Unknown tool: {name!r}")
        except FastMCPError as exc:
            return _refused(str(exc))
        except Exception:  # said in the log, not to the client
            logger.exception("a call of %r failed", name)
            error = {"code": mt.INTERNAL_ERROR, "message": "Internal server error"}
            return {"error": error}
        return {"result": _on_the_wire(result)}


def _may_be_plain_call(scope: Scope) -> bool:
    """Whether the headers are those of a call that the library would take."""
    if scope["type"] != "http" or scope["method"] != "POST":
        return False
    # The address without its slash is redirected.
    if scope["path"].removeprefix(scope.get("root_path", "")) != "/":
        return False
    if not isinstance(scope.get("user"), AuthenticatedUser):
        return False
    headers = Headers(scope=scope)
    length = headers.get("content-length", "")
    version = headers.get("mcp-protocol-version")
    return (
        length.isdecimal()
        # With both, the length says nothing about the body.
        and "transfer-encoding" not in headers
        and int(length) <= _MAX_BODY_BYTES
        and headers.get("content-type", "").split(";")[0].strip() == "application/json"
        and "application/json" in headers.get("accept", "")
        # Newer ones have more to check, in headers and `_meta`.
        and (version is None or version in HANDSHAKE_PROTOCOL_VERSIONS)
    )


def _plain_call(body: bytes) -> dict[str, Any] | None:
    """The request in `body` if it is a tool call with nothing out of the ordinary."""
    try:
        said = pydantic_core.from_json(body)
    except ValueError:
        return None
    if not isinstance(said, dict) or said.keys() != {
        "jsonrpc",
        "id",
        "method",
        "params",
    }:
        return None
    if (
        said["jsonrpc"] != "2.0"
        or said["method"] != "tools/call"
        or type(said["id"]) not in (int, str)
        or not _are_plain(said["params"])
    ):
        return None
    return said


def _are_plain(params: object) -> bool:
    if not isinstance(params, dict) or not params.keys() <= _PARAMS_KEYS:
        return False
    meta = params.get("_meta", {})
    return (
        isinstance(params.get("name"), str)
        and isinstance(params.get("arguments", {}), dict)
        and isinstance(meta, dict)
        and type(meta.get("progressToken", 0)) in (int, str)
        # The library's own additions, such as the version of a tool.
        and not any("fastmcp" in key for key in meta)
    )


def _again(body: bytes, receive: Receive) -> Receive:
    """`receive` for an app that finds the body still unread."""
    unread = True

    async def receive_again() -> Message:
        nonlocal unread
        if unread:
            unread = False
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return receive_again


def _refused(message: str) -> dict[str, Any]:
    content = [{"text": message, "type": "text"}]
    return {"result": {"content": content, "isError": True}}


def _on_the_wire(result: ToolResult) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "content": [
            block.model_dump(mode="json", by_alias=True, exclude_none=True)
            for block in result.content
        ],
        "isError": result.is_error,
    }
    if result.structured_content is not None:
        wire["structuredContent"] = result.structured_content
    if result.meta is not None:
        wire["_meta"] = result.meta
    return wire
