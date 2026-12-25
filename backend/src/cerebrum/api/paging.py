"""What the list routes share to answer a page at a time. Paging is asked for:
without `limit` a list comes whole, as the web app and its offline copy read
it."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Query, Response

# The cursor of the next page travels in a header, so that a list's body is
# the same with paging or without. `main.py` exposes it to other origins.
NEXT_CURSOR_HEADER = "X-Next-Cursor"

LimitParam = Annotated[
    int | None,
    Query(
        ge=1,
        le=500,
        description="The most to return. Without it, everything.",
    ),
]
CursorParam = Annotated[
    str | None,
    Query(description=f"The `{NEXT_CURSOR_HEADER}` header of the previous page."),
]

NEXT_CURSOR_DOC: dict[int | str, dict[str, Any]] = {
    200: {
        "headers": {
            NEXT_CURSOR_HEADER: {
                "description": (
                    "Pass as `cursor` for the next page. Left out on the last."
                ),
                "schema": {"type": "string"},
            }
        }
    }
}


def set_next_cursor(response: Response, cursor: str | None) -> None:
    if cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = cursor
