"""What a refused request answers: `detail`, a sentence for a person that may be
reworded, and `code`, a word for a program that stays."""

from __future__ import annotations

import logging

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from cerebrum.accounts.throttle import TooManyAttemptsError
from cerebrum.auth import TokenRefusedError
from cerebrum.auth_db import NO_DATABASE
from cerebrum.index.paging import InvalidCursorError
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
)
from cerebrum.read_only import (
    VaultFolderMissingError,
    VaultReadOnlyError,
    WriteAccessRequiredError,
)
from cerebrum.vaults import VaultFailedToStartError, VaultNotFoundError

logger = logging.getLogger(__name__)

# The code of a refusal raised `from` one of these. The first that fits counts.
_BY_CAUSE: tuple[tuple[type[Exception], str], ...] = (
    (NoteNotFoundError, "note_not_found"),
    (NoteAlreadyExistsError, "note_exists"),
    (NoteVersionConflictError, "note_changed"),
    (InvalidNotePathError, "invalid_path"),
    (InvalidNoteContentError, "invalid_note"),
    (VaultNotFoundError, "vault_not_found"),
    (WriteAccessRequiredError, "more_access_needed"),
    (VaultReadOnlyError, "vault_read_only"),
    (VaultFolderMissingError, "vault_unavailable"),
    (VaultFailedToStartError, "vault_unavailable"),
    (TokenRefusedError, "token_refused"),
)
# Any other refusal says no more than its status.
_BY_STATUS = {
    400: "invalid_request",
    401: "not_signed_in",
    403: "not_allowed",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "gone",
    413: "too_large",
    415: "unsupported_type",
    422: "invalid_request",
    429: "too_many_requests",
    500: "server_error",
    502: "unavailable",
    503: "unavailable",
}


class Refusal(HTTPException):
    """A refusal with a code of its own, where neither the cause nor the status
    tells it from others."""

    def __init__(self, status_code: int, detail: str, code: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


def code_of(exc: StarletteHTTPException) -> str:
    if isinstance(exc, Refusal):
        return exc.code
    for cause, code in _BY_CAUSE:
        if isinstance(exc.__cause__, cause):
            return code
    return _BY_STATUS.get(exc.status_code, "error")


def _answer(
    status: int, detail: object, code: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    content = {"detail": detail, "code": code}
    return JSONResponse(content, status_code=status, headers=headers)


async def _refused(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    headers = dict(exc.headers) if exc.headers else None
    return _answer(exc.status_code, exc.detail, code_of(exc), headers)


async def _invalid(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    return _answer(422, jsonable_encoder(exc.errors()), "invalid_request")


async def _half_a_character(_request: Request, exc: Exception) -> JSONResponse:
    """JSON can hold half of a character (`\\ud800`), which no file or database
    can. Logged, as it can come from a request that was carried out in part."""
    logger.warning("Refused a text with a broken character", exc_info=exc)
    return _answer(422, "The text has a broken character", "invalid_request")


async def _not_storable(_request: Request, exc: Exception) -> JSONResponse:
    """A character that PostgreSQL has no room for (NUL), an id beyond its
    numbers or a name too long for an index. Logged, as it can come from a request
    that was carried out in part."""
    logger.warning("The database refused a value", exc_info=exc)
    return _answer(422, "The database can't hold a value in this", "invalid_request")


async def _no_database(_request: Request, exc: Exception) -> JSONResponse:
    logger.error("The database doesn't answer", exc_info=exc)
    return _answer(503, NO_DATABASE, "unavailable")


async def _invalid_cursor(_request: Request, exc: Exception) -> JSONResponse:
    return _answer(422, str(exc), "invalid_cursor")


async def _vault_folder_missing(_request: Request, exc: Exception) -> JSONResponse:
    """The write net's missing-folder refusal (`read_only.py`) as the same
    503 `require_writable_vault` gives, for a folder that vanished after
    that check ran."""
    return _answer(503, str(exc), "vault_unavailable")


async def _too_many_attempts(_request: Request, exc: Exception) -> JSONResponse:
    """After several wrong passwords, on every route that takes one."""
    assert isinstance(exc, TooManyAttemptsError)
    wait = exc.wait
    told = f"{wait} seconds" if wait < 120 else f"{wait // 60 + 1} minutes"
    return _answer(
        429,
        f"Too many wrong passwords. Try again in {told}.",
        "too_many_attempts",
        {"Retry-After": str(wait)},
    )


async def _failed(_request: Request, _exc: Exception) -> JSONResponse:
    """The error itself is in the server's log, and none of it in the answer."""
    return _answer(500, "Something went wrong on the server", "server_error")


def add_error_answers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _refused)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(UnicodeEncodeError, _half_a_character)
    app.add_exception_handler(psycopg.DataError, _not_storable)
    app.add_exception_handler(psycopg.errors.ProgramLimitExceeded, _not_storable)
    app.add_exception_handler(psycopg.OperationalError, _no_database)
    app.add_exception_handler(InvalidCursorError, _invalid_cursor)
    app.add_exception_handler(VaultFolderMissingError, _vault_folder_missing)
    app.add_exception_handler(TooManyAttemptsError, _too_many_attempts)
    app.add_exception_handler(Exception, _failed)
