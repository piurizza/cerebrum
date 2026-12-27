from __future__ import annotations

import posixpath

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from cerebrum.activity import record_rest_activity, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    require_writable_vault,
)
from cerebrum.api.errors import Refusal
from cerebrum.attachments.service import (
    AttachmentTooLargeError,
    InvalidAttachmentPathError,
    UnsupportedAttachmentTypeError,
    find_vault_image,
    resolve_attachment_path,
    save_attachment,
    served_as,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.notes.service import InvalidNotePathError, resolve_written_note_path
from cerebrum.read_log import record_read
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime

router = APIRouter(prefix="/attachments")

UNSUPPORTED = (
    "Only images (PNG, JPEG, GIF, WebP), PDF, Word, Excel, PowerPoint and CSV files "
    "can be attached, and the file must be what its name says"
)


class AttachmentUploadResponse(BaseModel):
    """A named schema for `upload_attachment`'s response -- previously a
    bare `dict[str, str]`, which OpenAPI (and therefore the frontend's
    generated types, see `scripts/export_openapi_schema.py`) can only
    describe as a generic string-keyed object, not a `{path: string}`
    shape. Wire format is unchanged; this only gives the existing shape a
    name."""

    path: str


@router.post(
    "",
    response_model=AttachmentUploadResponse,
    dependencies=[Depends(require_writable_vault)],
)
async def upload_attachment(
    note_path: str,
    request: Request,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> AttachmentUploadResponse:
    """Accept a raw image or document body (no multipart/`UploadFile`) for an existing
    note and persist it via `attachments/service.py`'s `save_attachment`.

    Deliberately reads the body as a raw stream rather than binding an
    `UploadFile`/`File()` parameter: FastAPI's multipart binding fully
    parses/spools the request body before any application code (and
    therefore any size check) runs, which would defeat
    `max_attachment_size_bytes` for exactly the oversized-upload case this
    endpoint exists to reject.
    """
    settings = get_settings()

    try:
        note_file = resolve_written_note_path(
            vault.config.root, note_path, attaching=True
        )
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    if not note_file.is_file():
        raise Refusal(404, "Note not found", "note_not_found")

    # Cheap early-out on the client-declared Content-Length, before
    # touching request.stream() at all -- the header is untrusted (a
    # client can lie about it) so this is an optimization, not the sole
    # guard; save_attachment's own running-total check below is what
    # actually enforces the cap against the real bytes received.
    declared_size = request.headers.get("content-length")
    if declared_size is not None:
        try:
            declared_bytes = int(declared_size)
        except ValueError:
            declared_bytes = None
        if (
            declared_bytes is not None
            and declared_bytes > settings.max_attachment_size_bytes
        ):
            raise HTTPException(status_code=413, detail="Attachment too large")

    content_type = request.headers.get("content-type", "")

    try:
        relative_path = await save_attachment(
            vault.config.root,
            note_path,
            content_type,
            request.stream(),
            settings,
        )
    except UnsupportedAttachmentTypeError as exc:
        raise HTTPException(status_code=415, detail=UNSUPPORTED) from exc
    except AttachmentTooLargeError as exc:
        raise HTTPException(status_code=413, detail="Attachment too large") from exc

    record_rest_activity(
        auth_db,
        caller,
        vault.config.name,
        "attach",
        relative_path,
        {"note": note_path},
    )
    return AttachmentUploadResponse(path=relative_path)


class AttachmentLocation(BaseModel):
    path: str


# Declared before the catch-all `/{path:path}` route, which would
# otherwise match `/find` as a file name.
@router.get("/find", response_model=AttachmentLocation)
def find_attachment(
    name: str,
    from_note: str = Query("", alias="from"),
    vault: VaultRuntime = Depends(get_vault),
) -> AttachmentLocation:
    """Locate the image an Obsidian-style embed (`![[cat.png]]`) in the
    note at `from` refers to, anywhere in the vault outside hidden
    folders. Returns its vault-relative path, servable by the route
    below."""
    found = find_vault_image(vault.config.root, name, from_note)
    if found is None:
        raise HTTPException(status_code=404, detail="Attachment not found")
    return AttachmentLocation(path=found)


@router.get("/{path:path}")
def get_attachment(
    path: str,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> FileResponse:
    try:
        resolved = resolve_attachment_path(vault.config.root, path)
    except InvalidAttachmentPathError as exc:
        raise HTTPException(status_code=404, detail="Attachment not found") from exc
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found")

    # nosniff keeps the browser from second-guessing the content type.
    content_type, is_shown = served_as(resolved)
    if not is_shown:
        # An image is part of the note it is shown in.
        record_read(
            auth_db, caller, rest_channel(caller), vault, posixpath.normpath(path)
        )
    return FileResponse(
        resolved,
        media_type=content_type,
        filename=None if is_shown else resolved.name,
        headers={"X-Content-Type-Options": "nosniff"},
    )
