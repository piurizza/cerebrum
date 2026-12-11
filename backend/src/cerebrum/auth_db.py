from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

_SCHEMA_PATH = Path(__file__).parent / "auth_schema.sql"


def hash_token(token: str) -> str:
    """The at-rest hashing convention shared by every opaque token this
    codebase stores hashed-not-plaintext -- refresh tokens, personal API
    tokens, invite tokens, and the initial setup token's lookup-adjacent
    uses. SHA-256, not Argon2: these are already high-entropy random
    values (`secrets.token_urlsafe`), so slow/memory-hard hashing would
    add latency with no security benefit (KTD4)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# A new, separate lock from index/db.py's write_lock -- that one is scoped
# to serializing writers on *that* module's own connection object, and
# reusing it here would serialize unrelated index and auth writes against
# each other for no benefit. Same rationale as write_lock otherwise: this
# connection is shared across request handlers (some in Starlette's
# threadpool, one on the event loop), and WAL + busy_timeout alone don't
# make SQLite's per-connection "in a transaction" state safe across
# threads -- every multi-statement auth write sequence must take this lock
# for the duration of its `with auth_write_lock, conn:` block (see
# index/indexer.py for the idiom later units mirror here).
#
# This guards single-statement READS too, not just multi-statement
# writes -- confirmed by direct reproduction (30x concurrent-registration
# runs, ~15% failure rate) that an unlocked read against this connection
# can race a concurrent thread's locked write and surface as a raw
# `sqlite3.InterfaceError('bad parameter or other API misuse')`, not a
# clean application-level exception. Python's sqlite3 driver does not
# support true concurrent statement execution from multiple threads
# against one Connection object, even when the SQL itself is read-only and
# logically safe to interleave -- every `auth_db.execute()` call from
# application code, read or write, must be wrapped `with auth_write_lock:`
# (or `with auth_write_lock, conn:` when it also needs the transaction
# commit/rollback that context manager provides).
auth_write_lock = threading.Lock()


def connect(db_path: Path) -> sqlite3.Connection:
    # pylint: disable=duplicate-code
    # The opening lines mirror index/db.py's connect() (WAL mode,
    # busy_timeout, row_factory) by design -- a genuinely separate
    # database deliberately kept structurally parallel, not a shared
    # helper to dedupe, since it then diverges on purpose (see the
    # PRAGMAs below).
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    # Unlike index/db.py's database (a disposable cache, rebuildable from
    # the vault at any time -- see SPEC.md), this one is the sole record of
    # accounts, sessions, and tokens; there is no source to rebuild it
    # from. FULL (rather than WAL's usual NORMAL) forces an fsync on every
    # commit, so an OS crash or power loss can't silently roll back an
    # already-acknowledged write -- e.g. a revoked refresh token coming
    # back to life after an unclean shutdown. Auth writes (login, token
    # rotation, invite consumption) are low-frequency, so the extra fsync
    # latency this costs is immaterial next to that guarantee.
    conn.execute("PRAGMA synchronous = FULL")
    # Declared per-column in auth_schema.sql, but SQLite does not enforce
    # foreign keys unless this is set on every connection that touches
    # them -- unlike index/schema.sql, which has no cross-table references
    # and so never needed this.
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO instance (id, audience) VALUES (1, ?)",
            (f"cerebrum:{secrets.token_hex(16)}",),
        )
    _migrate(conn)
    return conn


def _token_columns(conn: sqlite3.Connection) -> set[str]:
    return {row["name"] for row in conn.execute("PRAGMA table_info(api_tokens)")}


def _add_token_read_only_and_created_by(conn: sqlite3.Connection) -> None:
    """Step 1: `api_tokens.read_only` and `api_tokens.created_by` (see
    auth_schema.sql). Each column is checked first, so a database that
    already has one or both -- an upgrade cut short outside a transaction
    -- still reaches version 1."""
    columns = _token_columns(conn)
    if "read_only" not in columns:
        conn.execute(
            "ALTER TABLE api_tokens ADD COLUMN read_only INTEGER NOT NULL DEFAULT 0"
        )
    if "created_by" not in columns:
        conn.execute(
            "ALTER TABLE api_tokens ADD COLUMN created_by INTEGER REFERENCES users(id)"
        )


def _rebuild_vault_rules_for_the_ladder(conn: sqlite3.Connection) -> None:
    """Step 2: `vault_rules.role` takes every rung of the ladder (none,
    read, propose, write, maintainer, owner) where it took `read`, `write`
    and `none`. SQLite cannot change a CHECK in place, so the table is
    rebuilt and its rows copied across. A table that already allows the new
    rungs -- one created by auth_schema.sql on a new database -- is left
    alone."""
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'vault_rules'"
    ).fetchone()
    if sql is None or "maintainer" in sql["sql"]:
        return
    conn.execute("ALTER TABLE vault_rules RENAME TO vault_rules_before_ladder")
    conn.execute(
        """
        CREATE TABLE vault_rules (
            user_id    INTEGER NOT NULL REFERENCES users(id),
            vault_name TEXT NOT NULL,
            role       TEXT NOT NULL CHECK (
                role IN ('none', 'read', 'propose', 'write', 'maintainer', 'owner')
            ),
            UNIQUE (user_id, vault_name)
        )
        """
    )
    conn.execute(
        "INSERT INTO vault_rules (user_id, vault_name, role)"
        " SELECT user_id, vault_name, role FROM vault_rules_before_ladder"
        " ORDER BY rowid"
    )
    conn.execute("DROP TABLE vault_rules_before_ladder")


def _add_responsible_user(conn: sqlite3.Connection) -> None:
    """Step 3: `users.responsible_user_id`, the person answerable for an
    agent account (see auth_schema.sql). An agent is an account with no
    password and no linked provider identity -- the test
    `accounts/service.can_sign_in` makes, spelled out here so this step
    stays what it was when it shipped.

    Each existing agent's person is the admin who minted its earliest
    admin-minted token, as long as that admin is still active; failing that
    the first active admin, so an upgrade never stops an agent that worked
    the day before. With no active admin at all the agent is left without
    one and is refused until an admin assigns a person."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    if "responsible_user_id" not in columns:
        conn.execute(
            "ALTER TABLE users ADD COLUMN responsible_user_id INTEGER"
            " REFERENCES users(id)"
        )
    conn.execute(
        """
        UPDATE users SET responsible_user_id = COALESCE(
            (
                SELECT creator.id FROM users AS creator
                WHERE creator.is_active = 1 AND creator.id = (
                    SELECT first.created_by FROM api_tokens AS first
                    WHERE first.user_id = users.id AND first.created_by IS NOT NULL
                    ORDER BY first.created_at, first.id LIMIT 1
                )
            ),
            (
                SELECT MIN(admin.id) FROM users AS admin
                WHERE admin.is_admin = 1 AND admin.is_active = 1
            )
        )
        WHERE users.responsible_user_id IS NULL
            AND users.password_hash = '!no-password'
            AND NOT EXISTS (
                SELECT 1 FROM oidc_identities WHERE user_id = users.id
            )
        """
    )


# Changes to tables that already exist, in order: step N takes the database
# from `PRAGMA user_version` N - 1 to N. A brand-new database starts at 0
# and runs every step, so a fresh install and an upgraded one end with the
# same columns. A new table needs no step -- auth_schema.sql's
# `CREATE TABLE IF NOT EXISTS` already adds it to an existing database
# (that is how `vault_settings` arrived).
# Append only: a step that has shipped never changes.
_MIGRATIONS: tuple[Callable[[sqlite3.Connection], None], ...] = (
    _add_token_read_only_and_created_by,
    _rebuild_vault_rules_for_the_ladder,
    _add_responsible_user,
)


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply each pending step of `_MIGRATIONS`, one transaction per step.
    The step and its version bump commit together or not at all, so a
    failed step leaves the database at the previous version, ready to retry
    on the next start. The version is read again once BEGIN IMMEDIATE holds
    SQLite's write lock, in case another process opening the same file
    applied the step first."""
    with auth_write_lock:
        while _user_version(conn) < len(_MIGRATIONS):
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                version = _user_version(conn)
                if version < len(_MIGRATIONS):
                    _MIGRATIONS[version](conn)
                    conn.execute(f"PRAGMA user_version = {version + 1}")


def token_audience(auth_db: sqlite3.Connection) -> str:
    """This instance's access-token audience (see `instance` in
    auth_schema.sql). The caller holds `auth_write_lock`."""
    row = auth_db.execute("SELECT audience FROM instance WHERE id = 1").fetchone()
    return str(row["audience"])
