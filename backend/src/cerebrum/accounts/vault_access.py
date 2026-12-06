from __future__ import annotations

import sqlite3
from typing import Literal

from cerebrum.auth_db import auth_write_lock
from cerebrum.settings import VaultConfig

VaultRole = Literal["write", "read"]


def vault_role(
    auth_db: sqlite3.Connection, user_id: str, vault: VaultConfig
) -> VaultRole | None:
    """What the account `user_id` may do in `vault`: `write`, `read`, or
    nothing (`None`). The one place that decides vault access -- REST and
    MCP both ask it, so per-account grants later replace only this body.

    Every account may use the main vault. Only admins may use the others.
    A read-only vault caps the answer at `read`.

    `is_admin` is read fresh on every call, never from a token claim, for
    the same reason as `api/deps.py`'s `require_admin`: a demoted admin
    loses the other vaults on their next request. A missing account is
    treated as not admin."""
    if not vault.is_default:
        # Locked even though it's a single read -- see `auth_db.py`'s
        # `auth_write_lock` docstring.
        with auth_write_lock:
            row = auth_db.execute(
                "SELECT is_admin FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        if row is None or not row["is_admin"]:
            return None
    return "read" if vault.read_only else "write"
