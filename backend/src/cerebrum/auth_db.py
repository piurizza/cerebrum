from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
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


type Connection = sqlite3.Connection


class AccountsStore:
    """The accounts database, only reached in one of two blocks:

        with auth_db.reading() as conn:
        with auth_db.writing() as conn:

    Neither can be entered inside the other. A function that is given a
    `Connection` is one part of its caller's block, and one that is given the
    store opens its own."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn
        # One connection for every thread, which can't run two statements at
        # once: even two reads fail with `sqlite3.InterfaceError`.
        self._lock = threading.Lock()
        self._holder: int | None = None
        self._after_commit: list[Callable[[], None]] = []

    @contextmanager
    def reading(self) -> Iterator[Connection]:
        """What the block reads belongs together. It writes nothing."""
        with self._held():
            try:
                yield self._conn
            finally:
                wrote = self._conn.in_transaction
                if wrote:
                    self._conn.rollback()
            if wrote:
                raise RuntimeError("a write in `reading()`: use `writing()`")

    @contextmanager
    def writing(self) -> Iterator[Connection]:
        """One transaction, undone if the block raises. No other writes in the
        meantime, so what the block has read stays true until it ends."""
        with self._held():
            self._after_commit = []
            with self._conn:
                yield self._conn
            for then in self._after_commit:
                then()

    def after_commit(self, then: Callable[[], None]) -> None:
        """Called in a `writing()` block: do `then` once it has committed, and
        before the next block begins. For what the server keeps in memory, which
        must follow the database and never be ahead of it."""
        self._after_commit.append(then)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _held(self) -> Iterator[None]:
        me = threading.get_ident()
        if self._holder == me:
            # It would wait for itself for ever.
            raise RuntimeError("already in a block of the accounts database")
        with self._lock:
            self._holder = me
            try:
                yield
            finally:
                self._holder = None


def connect(db_path: Path) -> AccountsStore:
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
        conn.execute("INSERT OR IGNORE INTO instance_settings (id) VALUES (1)")
    _migrate(conn)
    return AccountsStore(conn)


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


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _rebuild_vault_rules_for_the_ladder(conn: sqlite3.Connection) -> None:
    """Step 2: vaults get an identity, and `vault_rules` follows it.

    `vault_rules` was keyed by a vault's name (`vault_name`) and its `role`
    took `read`, `write` and `none`. It is now keyed by `vaults.id` and takes
    every rung of the ladder (none, read, propose, write, maintainer, owner).
    SQLite cannot change a CHECK or a key in place, so the table is rebuilt
    and its rows copied across, each name mapped to a `vaults` row: one per
    distinct name that has a rule or is in `runtime_vaults`, which this step
    folds into `vaults` and drops. A name is `@main` for the main vault, a
    `runtime` vault when `runtime_vaults` has it (kept with its dates and
    removal), and an `env` vault otherwise. Rows for the main and env vaults
    carry no folder yet; the first startup after this step fills it in
    (`accounts/vault_identity.reconcile_vaults`).

    A table that already has `vault_id` -- one created by auth_schema.sql on
    a new database -- is left alone.

    This step changed before it shipped. A development database that ran the
    earlier form of steps 2 or 3 is at version 2 or 3 with `vault_rules`
    still keyed by name and a `vault_settings` table; `_migrate` refuses it
    with a message rather than repair it. Delete such a database and start
    again."""
    columns = _table_columns(conn, "vault_rules")
    if not columns or "vault_id" in columns:
        return
    # The names the old table and `runtime_vaults` know, each a vault.
    has_runtime = bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table'"
            " AND name = 'runtime_vaults'"
        ).fetchone()
    )
    now = datetime.now(UTC).isoformat()
    if has_runtime:
        conn.execute(
            "INSERT INTO vaults (key, source, created_at, created_by, removed_at)"
            " SELECT name, 'runtime', created_at,"
            "  (SELECT id FROM users WHERE username = runtime_vaults.created_by),"
            "  removed_at FROM runtime_vaults ORDER BY created_at, name"
        )
    conn.execute(
        "INSERT INTO vaults (key, source, created_at)"
        " SELECT DISTINCT vault_name,"
        "  CASE WHEN vault_name = '@main' THEN 'main' ELSE 'env' END, ?"
        " FROM vault_rules WHERE vault_name NOT IN (SELECT key FROM vaults)"
        " ORDER BY vault_name",
        (now,),
    )
    conn.execute("ALTER TABLE vault_rules RENAME TO vault_rules_before_ladder")
    conn.execute(
        """
        CREATE TABLE vault_rules (
            vault_id INTEGER NOT NULL REFERENCES vaults(id),
            user_id  INTEGER NOT NULL REFERENCES users(id),
            role     TEXT NOT NULL CHECK (
                role IN ('none', 'read', 'propose', 'write', 'maintainer', 'owner')
            ),
            PRIMARY KEY (vault_id, user_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO vault_rules (vault_id, user_id, role)"
        " SELECT vaults.id, old.user_id, old.role"
        " FROM vault_rules_before_ladder AS old"
        " JOIN vaults ON vaults.key = old.vault_name"
        " ORDER BY old.rowid"
    )
    conn.execute("DROP TABLE vault_rules_before_ladder")
    conn.execute("DROP TABLE IF EXISTS runtime_vaults")


def _add_account_kind_and_responsible_user(conn: sqlite3.Connection) -> None:
    """Step 3: `users.kind` and `users.responsible_user_id` (see
    auth_schema.sql).

    `kind` is 'agent' for an account that cannot sign in and 'person' for any
    other. Existing accounts get it from the one test there was before: no
    password (`!no-password`) and no linked provider identity. That test is
    spelled out here, and only here, so this step stays what it was when it
    shipped.

    Both are added with ADD COLUMN, because a rebuild of `users` -- which
    other tables point at -- needs `PRAGMA foreign_keys = OFF`, and that is a
    no-op inside the transaction a step runs in. SQLite accepts a CHECK in
    ADD COLUMN, also one that names another column, and it holds for every
    later insert and update, so the rule that only an agent has a responsible
    person is a CHECK on `kind` rather than a trigger. Each column is checked
    first, so a database that already has one -- an upgrade cut short outside
    a transaction -- still reaches version 3.

    Each existing agent's person is the admin who minted its earliest
    admin-minted token, as long as that admin is still active; failing that
    the first active admin, so an upgrade never stops an agent that worked
    the day before. With no active admin at all the agent is left without
    one and is refused until an admin assigns a person."""
    columns = _table_columns(conn, "users")
    if "responsible_user_id" not in columns:
        conn.execute(
            "ALTER TABLE users ADD COLUMN responsible_user_id INTEGER"
            " REFERENCES users(id)"
        )
    if "kind" not in columns:
        conn.execute(
            "ALTER TABLE users ADD COLUMN kind TEXT NOT NULL DEFAULT 'person'"
            " CHECK (kind IN ('person', 'agent')"
            " AND (kind = 'agent' OR responsible_user_id IS NULL))"
        )
    conn.execute(
        """
        UPDATE users SET kind = 'agent'
        WHERE users.password_hash = '!no-password'
            AND NOT EXISTS (
                SELECT 1 FROM oidc_identities WHERE user_id = users.id
            )
        """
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
        WHERE users.responsible_user_id IS NULL AND users.kind = 'agent'
        """
    )


def _add_token_limits(conn: sqlite3.Connection) -> None:
    """Step 4: when a token ends and the vaults it is for, and the longest an
    instance lets a token last (see auth_schema.sql)."""
    columns = _token_columns(conn)
    if "expires_at" not in columns:
        conn.execute("ALTER TABLE api_tokens ADD COLUMN expires_at TEXT")
    if "vaults" not in columns:
        conn.execute("ALTER TABLE api_tokens ADD COLUMN vaults TEXT")
    if "token_max_days" not in _table_columns(conn, "instance_settings"):
        conn.execute(
            "ALTER TABLE instance_settings ADD COLUMN token_max_days INTEGER"
            " CHECK (token_max_days >= 0)"
        )


def _add_daily_heading(conn: sqlite3.Connection) -> None:
    """Step 5: how a vault's new daily notes write their date."""
    if "daily_heading" not in _table_columns(conn, "vault_preferences"):
        conn.execute("ALTER TABLE vault_preferences ADD COLUMN daily_heading TEXT")


# Changes to tables that already exist, in order: step N takes the database
# from `PRAGMA user_version` N - 1 to N. A brand-new database starts at 0
# and runs every step, so a fresh install and an upgraded one end with the
# same columns. A new table needs no step -- auth_schema.sql's
# `CREATE TABLE IF NOT EXISTS` already adds it to an existing database
# (that is how `vault_policy` and `vaults` arrived).
# Append only: a step that has shipped never changes.
_MIGRATIONS: tuple[Callable[[sqlite3.Connection], None], ...] = (
    _add_token_read_only_and_created_by,
    _rebuild_vault_rules_for_the_ladder,
    _add_account_kind_and_responsible_user,
    _add_token_limits,
    _add_daily_heading,
)


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


_DEVELOPMENT_DATABASE = (
    "This accounts database was made by a development build from before "
    "vaults had an identity (it is at schema version {version} and its vault "
    "rules are keyed by vault name), and cannot be upgraded. Delete {path} "
    "(and its -wal and -shm files) and start again; it holds accounts, "
    "tokens and rules, so only do that for a database you can lose."
)


def _refuse_development_database(conn: sqlite3.Connection) -> None:
    """Steps 2 and 3 changed before any release shipped them. A database
    that already ran the earlier form is past version 1 but still has the
    old `vault_rules`; its steps will not run again, so say so now instead
    of failing in a query later. Only development builds made such
    databases -- a release's database is at version 1 or 3."""
    version = _user_version(conn)
    if version >= 2 and "vault_id" not in _table_columns(conn, "vault_rules"):
        path = conn.execute("PRAGMA database_list").fetchone()["file"]
        raise RuntimeError(_DEVELOPMENT_DATABASE.format(version=version, path=path))


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply each pending step of `_MIGRATIONS`, one transaction per step.
    The step and its version bump commit together or not at all, so a
    failed step leaves the database at the previous version, ready to retry
    on the next start. The version is read again once BEGIN IMMEDIATE holds
    SQLite's write lock, in case another process opening the same file
    applied the step first."""
    _refuse_development_database(conn)
    while _user_version(conn) < len(_MIGRATIONS):
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            version = _user_version(conn)
            if version < len(_MIGRATIONS):
                _MIGRATIONS[version](conn)
                conn.execute(f"PRAGMA user_version = {version + 1}")


def token_audience(conn: Connection) -> str:
    """This instance's access-token audience (see `instance` in
    auth_schema.sql)."""
    row = conn.execute("SELECT audience FROM instance WHERE id = 1").fetchone()
    return str(row["audience"])
