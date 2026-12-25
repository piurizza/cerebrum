"""The address of the person's device in the server's request lines. Behind nginx
every request comes from nginx, so uvicorn alone would log one address for all."""

from __future__ import annotations

import logging
from contextvars import ContextVar

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from cerebrum.api.deps import device_address

_client: ContextVar[str | None] = ContextVar("client", default=None)


class RememberClient:
    """Keep the address for the line uvicorn logs when the answer starts, which
    is in the same task."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            _client.set(device_address(Request(scope)))
        await self._app(scope, receive, send)


def name_client(record: logging.LogRecord) -> bool:
    """A filter that never drops a line. Uvicorn gives the address first."""
    client = _client.get()
    if client and isinstance(record.args, tuple) and len(record.args) == 5:
        record.args = (client, *record.args[1:])
    return True


def log_clients() -> None:
    access = logging.getLogger("uvicorn.access")
    if name_client not in access.filters:
        access.addFilter(name_client)
