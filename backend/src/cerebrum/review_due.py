"""Which of the notes that were just found someone should have read again: the
due and the stale ones of the Review page (`index/reviews.py`)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from cerebrum.accounts.vault_access import rule_key
from cerebrum.accounts.vault_policy import lately_read_review_period
from cerebrum.auth_db import AccountsStore
from cerebrum.index.reviews import overdue_among
from cerebrum.settings_store import current_settings
from cerebrum.vaults import VaultRuntime


def review_due(
    auth_db: AccountsStore, vault: VaultRuntime, paths: list[str]
) -> dict[str, date]:
    """Since when each of `paths` is due for a review, without those that are not."""
    if not paths:
        return {}
    return overdue_among(
        vault.index,
        paths,
        current_settings().vault_date(datetime.now(UTC)),
        lately_read_review_period(auth_db, rule_key(vault.config)),
        skipped_folders=(vault.config.daily_note_folder, vault.config.templates_folder),
    )
