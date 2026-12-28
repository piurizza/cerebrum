"""Setting a note's properties, and the notes to read again."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_policy import get_vault_policy
from cerebrum.activity import record_rest_activity, rest_change, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    refuse_unknown_query,
    require_writable_vault,
)
from cerebrum.api.trash import (
    note_refusals_as_http_errors,
    save_conflicts_as_http_errors,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.index.reviews import ReviewList, due_notes, stale_notes
from cerebrum.index.search_query import property_key
from cerebrum.notes.frontmatter_edit import Scalar
from cerebrum.notes.models import Note
from cerebrum.notes.service import set_note_properties
from cerebrum.read_log import record_read
from cerebrum.settings_store import current_settings
from cerebrum.vaults import VaultRuntime

router = APIRouter()

_Key = Annotated[str, Field(pattern=r"^[^\W_]([\w .-]{0,98}\w)?$")]
_Value = (
    Annotated[StrictStr, Field(max_length=1000)]
    | StrictBool
    | StrictInt
    | Annotated[StrictFloat, Field(allow_inf_nan=False)]
    | None
)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Every save sets them.
_KEPT_BY_SAVES = {"created", "updated"}


class SetPropertiesRequest(BaseModel):
    # A null takes the key out. A text such as `2027-01-15` is saved as a date.
    set: Annotated[dict[_Key, _Value], Field(min_length=1, max_length=20)]
    # The note's `version` when it was loaded.
    base_version: str


@router.patch(
    "/notes/{path:path}/properties",
    response_model=Note,
    dependencies=[Depends(require_writable_vault)],
)
def patch_properties(
    path: str,
    body: SetPropertiesRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> Note:
    """Set frontmatter keys of a note and leave the rest as it is. 412 when the
    note changed since `base_version`, so of two people changing one property,
    one is told. A list can't be set this way."""
    if kept := _KEPT_BY_SAVES & {property_key(key) for key in body.set}:
        raise HTTPException(
            status_code=422, detail=f"Every save sets {min(kept)!r}; leave it out"
        )
    changes = {key: _typed(value) for key, value in body.set.items()}
    with (
        save_conflicts_as_http_errors(),
        note_refusals_as_http_errors(),
        rest_change(vault.config.root, caller, "edit"),
    ):
        note = set_note_properties(
            vault.config.root, path, changes, expected_version=body.base_version
        )
    sync_note_in_index(vault.index, vault.config.root, path)
    record_rest_activity(auth_db, caller, vault.config.name, "edit", path)
    record_read(auth_db, caller, rest_channel(caller), vault, path)
    return note


def _typed(value: Scalar | None) -> Scalar | None:
    if isinstance(value, str) and _DAY.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return value


class ReviewLists(BaseModel):
    # The day the lists are for, in the vault's time zone.
    today: date
    # The vault's review period, null when none is set.
    period_days: int | None
    # Due by their `review_by`, or a period after `reviewed`.
    due: ReviewList
    # Not changed for a period, and without either. Empty without a period.
    stale: ReviewList


@router.get(
    "/reviews",
    response_model=ReviewLists,
    dependencies=[Depends(refuse_unknown_query)],
)
def list_reviews(
    limit: int = Query(100, ge=1, le=500, description="The most in each list."),
    vault: VaultRuntime = Depends(get_vault),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> ReviewLists:
    """The notes to read again. Notes that `superseded_by` marks as replaced are
    in neither list, daily notes and templates not in `stale`."""
    period = get_vault_policy(auth_db, rule_key(vault.config)).review_period_days
    today = current_settings().vault_date(datetime.now(UTC))
    stale = ReviewList(total=0, notes=[])
    if period is not None and period < today.toordinal():
        stale = stale_notes(
            vault.index,
            today - timedelta(days=period),
            limit,
            skipped_folders=(
                vault.config.daily_note_folder,
                vault.config.templates_folder,
            ),
        )
    return ReviewLists(
        today=today,
        period_days=period,
        due=due_notes(vault.index, today, period, limit),
        stale=stale,
    )
