"""Changes that wait for someone with write access: what a create, an edit or
a delete of an account with propose access becomes (`proposals.py`)."""

from __future__ import annotations

import logging
import posixpath
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from cerebrum.accounts.vault_access import at_least
from cerebrum.activity import record_rest_activity, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault_access,
    refuse_unknown_query,
    require_proposable_vault,
    require_writable_vault,
)
from cerebrum.api.trash import (
    note_refusals_as_http_errors,
    save_conflicts_as_http_errors,
)
from cerebrum.auth import Caller
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.notes.models import Note
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import InvalidNotePathError, NoteNotFoundError, read_note
from cerebrum.proposals import (
    MOST_CHARACTERS,
    Proposal,
    ProposalChangedError,
    ProposalError,
    ProposalExistsError,
    ProposalNotFoundError,
    ProposalText,
    VaultProposals,
)
from cerebrum.read_log import record_read
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultAccess, VaultRuntime

logger = logging.getLogger(__name__)

router = APIRouter()

# What the note routes answer an account with propose access.
PROPOSED: dict[int | str, dict[str, object]] = {
    202: {
        "model": Proposal,
        "description": "Nothing was changed: the change was proposed, for someone "
        "with write access to accept",
    }
}
_NOT_FOUND = "There is no such proposal"


class Proposals(BaseModel):
    proposals: list[Proposal]
    total: int


class ProposalToReview(ProposalText):
    # The note as it is now: null when there is none.
    current_version: str | None
    current_text: str | None
    # Why the note can't be shown, though it is there: `current_version` is null
    # then too, and the proposal can't be accepted.
    problem: str | None = None


class ReviseRequest(BaseModel):
    revision: int
    # The `current_version` the text was compared with; null for no note.
    version: str | None
    text: str = Field(max_length=MOST_CHARACTERS)


class AcceptRequest(BaseModel):
    revision: int
    # The `current_version` the proposal was compared with; null for no note.
    version: str | None
    # What to save instead of the proposed text.
    text: str | None = Field(None, max_length=MOST_CHARACTERS)


class RejectRequest(BaseModel):
    revision: int
    reason: str = Field(min_length=1, max_length=2000)


@contextmanager
def proposal_refusals_as_http_errors() -> Iterator[None]:
    try:
        with note_refusals_as_http_errors(), save_conflicts_as_http_errors():
            yield
    except ProposalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProposalChangedError, ProposalExistsError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProposalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def propose_save(  # pylint: disable=too-many-arguments
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: VaultRuntime,
    path: str,
    text: str,
    *,
    must_not_exist: bool,
    expected_version: str | None,
) -> Proposal:
    """`PUT /notes/{path}` of an account with propose access."""
    path = posixpath.normpath(path)
    with proposal_refusals_as_http_errors():
        made = VaultProposals(auth_db, vault.config).save(
            caller,
            rest_channel(caller),
            path,
            text,
            must_not_exist=must_not_exist,
            expected_version=expected_version,
        )
    _record(auth_db, caller, vault, "propose", made)
    return made


def propose_delete(
    auth_db: sqlite3.Connection, caller: Caller, vault: VaultRuntime, path: str
) -> Proposal:
    with proposal_refusals_as_http_errors():
        made = VaultProposals(auth_db, vault.config).delete(
            caller, rest_channel(caller), posixpath.normpath(path)
        )
    _record(auth_db, caller, vault, "propose", made)
    return made


def _record(
    auth_db: sqlite3.Connection,
    caller: Caller,
    vault: VaultRuntime,
    action: str,
    proposal: Proposal,
) -> None:
    detail: dict[str, object] = {"proposal": proposal.id, "kind": proposal.kind}
    if proposal.author_id != int(caller.user_id):
        detail["proposed_by"] = proposal.author
    record_rest_activity(
        auth_db, caller, vault.config.name, action, proposal.path, detail
    )


def _store(
    access: VaultAccess = Depends(get_vault_access),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> VaultProposals:
    return VaultProposals(auth_db, access.runtime.config)


def _seen(
    proposal_id: int, access: VaultAccess, caller: Caller, store: VaultProposals
) -> ProposalText:
    """The proposal, for its author or whoever may write. For others there is
    none: a text that was never accepted is not theirs to read."""
    with proposal_refusals_as_http_errors():
        found = store.get(proposal_id)
    if found.author_id != int(caller.user_id) and not at_least(access.role, "write"):
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return found


@router.get(
    "/proposals",
    response_model=Proposals,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_proposals(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    state: Literal["open", "decided"] = "open",
    path: str | None = Query(None, description="Only those for the note here."),
    limit: int = Query(100, ge=1, le=500),
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
) -> Proposals:
    """The proposed changes, the newest first: everyone's for an account that may
    write, otherwise your own. A decided one is listed for 90 days."""
    author = None if at_least(access.role, "write") else int(caller.user_id)
    found, total = store.listed(
        author=author, is_open=state == "open", limit=limit, path=path
    )
    return Proposals(proposals=found, total=total)


@router.get("/proposals/{proposal_id}", response_model=ProposalToReview)
def get_proposal(
    proposal_id: int,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> ProposalToReview:
    """One proposal with its text, the text it was made from and the note as it
    is now, for whoever proposed it or may write."""
    found = _seen(proposal_id, access, caller, store)
    record_read(
        auth_db,
        caller,
        rest_channel(caller),
        access.runtime,
        found.path,
        {"proposal": found.id},
    )
    now: Note | None = None
    problem = None
    try:
        now = read_note(access.runtime.config.root, found.path)
    except InvalidNoteContentError as exc:
        problem = str(exc)
    except (NoteNotFoundError, InvalidNotePathError):
        pass
    return ProposalToReview(
        **found.model_dump(),
        current_version=None if now is None else now.version,
        current_text=None if now is None else now.content,
        problem=problem,
    )


@router.put(
    "/proposals/{proposal_id}",
    response_model=Proposal,
    dependencies=[Depends(require_proposable_vault)],
)
def revise_proposal(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    proposal_id: int,
    body: ReviseRequest,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Proposal:
    """Change the text you proposed. 409 when it is decided, or `revision` is not
    its newest, 412 when the note is no longer at `version`."""
    _own(_seen(proposal_id, access, caller, store), caller)
    with proposal_refusals_as_http_errors():
        made = store.revise(proposal_id, body.revision, body.text, version=body.version)
    _record(auth_db, caller, access.runtime, "propose", made)
    return made


def _own(found: Proposal, caller: Caller) -> None:
    if found.author_id != int(caller.user_id):
        raise HTTPException(status_code=403, detail="Only its author can do this")


@router.post("/proposals/{proposal_id}/withdraw", response_model=Proposal)
def withdraw_proposal(
    proposal_id: int,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Proposal:
    """Take back what you proposed."""
    _own(_seen(proposal_id, access, caller, store), caller)
    with proposal_refusals_as_http_errors():
        withdrawn = store.withdraw(proposal_id)
    _record(auth_db, caller, access.runtime, "withdraw-proposal", withdrawn)
    return withdrawn


@router.post(
    "/proposals/{proposal_id}/accept",
    response_model=Proposal,
    dependencies=[Depends(require_writable_vault)],
)
def accept_proposal(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    proposal_id: int,
    body: AcceptRequest,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Proposal:
    """Save what was proposed, or delete the note where that was proposed. The
    history names its author. 412 when the note is no longer at `version`, 409 when
    the proposal is no longer at `revision`."""
    runtime = access.runtime
    with proposal_refusals_as_http_errors():
        accepted, note, trashed = store.accept(
            caller,
            proposal_id,
            body.revision,
            version=body.version,
            text=body.text,
            trash_days=get_settings().cerebrum_trash_retention_days,
        )
    try:
        sync_note_in_index(runtime.conn, runtime.config.root, accepted.path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception("Failed to update index for %s", accepted.path)
    detail: dict[str, object] = {
        "proposal": accepted.id,
        "proposed_by": accepted.author,
    }
    if trashed is not None:
        detail["trash"] = trashed
    action = "delete" if note is None else "create" if body.version is None else "edit"
    record_rest_activity(
        auth_db, caller, runtime.config.name, action, accepted.path, detail
    )
    return accepted


@router.post(
    "/proposals/{proposal_id}/reject",
    response_model=Proposal,
    dependencies=[Depends(require_writable_vault)],
)
def reject_proposal(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    proposal_id: int,
    body: RejectRequest,
    access: VaultAccess = Depends(get_vault_access),
    caller: Caller = Depends(get_caller),
    store: VaultProposals = Depends(_store),
    auth_db: sqlite3.Connection = Depends(get_auth_db),
) -> Proposal:
    """Refuse a proposal, with a reason its author reads."""
    with proposal_refusals_as_http_errors():
        rejected = store.reject(caller, proposal_id, body.revision, body.reason)
    _record(auth_db, caller, access.runtime, "reject-proposal", rejected)
    return rejected
