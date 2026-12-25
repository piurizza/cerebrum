-- auth_db.py's migration step 3 adds two columns to `users`, so a new
-- database and an upgraded one reach them the same way (SQLite cannot
-- rebuild `users` inside a migration, see `_migrate`):
--   `kind`: 'person' or 'agent'. An agent is an account that cannot sign in,
--     reached through its tokens only; it has no password (`password_hash`
--     is the `!no-password` marker) and no provider identity. A person signs
--     in with a password or a provider, so `kind` says what the hash alone
--     cannot: a provider person has the marker too.
--   `responsible_user_id`: the person answerable for an agent, set for an
--     agent and never for a person (a CHECK on `kind` says so; an agent
--     may lack one only when no admin was active to be handed it).
CREATE TABLE IF NOT EXISTS users (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    username              TEXT NOT NULL UNIQUE,
    password_hash         TEXT NOT NULL,
    is_admin              INTEGER NOT NULL DEFAULT 0,
    is_active             INTEGER NOT NULL DEFAULT 1,
    created_at            TEXT NOT NULL,
    -- Unused since 0.9.0 (see accounts/throttle.py); an older version that
    -- opens this database still reads both.
    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until          TEXT
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL,
    family_id  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_refresh_tokens_user_id ON refresh_tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_refresh_tokens_family_id ON refresh_tokens(family_id);
-- Every refresh rotation looks this up by exact token_hash (accounts/sessions.py's
-- refresh_session()); without this index, a table that only ever grows (rotation
-- inserts a new row per refresh and never prunes) forces a full scan on a lookup
-- that runs roughly every access-token TTL for every active session.
CREATE INDEX IF NOT EXISTS idx_refresh_tokens_token_hash ON refresh_tokens(token_hash);

-- auth_db.py's migration step 1 adds `read_only` (1 for a token that may
-- only read notes) and `created_by` (the admin who minted the token for
-- another account; NULL when the owner made it). Step 4 adds `expires_at`
-- (NULL: never) and `vaults` (a JSON list of the `vaults.id` it is for; NULL:
-- every vault of its account), and `instance_settings.token_max_days`. They
-- are not declared here, so a new database and an upgraded one reach them the
-- same way.
CREATE TABLE IF NOT EXISTS api_tokens (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_api_tokens_user_id ON api_tokens(user_id);
-- Every request authenticated by a personal API token looks this up by
-- exact token_hash (auth.py's _verify_api_token()) -- same rationale as
-- refresh_tokens.token_hash above.
CREATE INDEX IF NOT EXISTS idx_api_tokens_token_hash ON api_tokens(token_hash);

CREATE TABLE IF NOT EXISTS invites (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash   TEXT NOT NULL,
    created_by   INTEGER NOT NULL REFERENCES users(id),
    expires_at   TEXT NOT NULL,
    consumed_at  TEXT,
    consumed_by  INTEGER REFERENCES users(id)
);
-- Same rationale as the two token_hash indexes above -- invite redemption
-- (accounts/service.py's find_valid_invite_token_hash()) looks this up by
-- exact hash too; cheap to add alongside the other two while touching this
-- file, even though invite volume is low at this app's household scale.
CREATE INDEX IF NOT EXISTS idx_invites_token_hash ON invites(token_hash);

-- A link from an admin that sets a new password once (`accounts/lifecycle.py`),
-- one per account.
CREATE TABLE IF NOT EXISTS password_resets (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL
);

-- The accounts whose personal data is gone. They never come back.
CREATE TABLE IF NOT EXISTS erased_accounts (
    user_id   INTEGER PRIMARY KEY REFERENCES users(id),
    erased_at TEXT NOT NULL
);

-- An account's link to an identity at the OpenID Connect provider: `sub`
-- as issued by `issuer`. Lookups always use the configured issuer, so after
-- the operator switches provider, old rows are inert rather than wrong.
-- `display_name` is the preferred username or email at link time, for
-- Settings only -- never matched against anything.
CREATE TABLE IF NOT EXISTS oidc_identities (
    issuer       TEXT NOT NULL,
    subject      TEXT NOT NULL,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    display_name TEXT,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (issuer, subject)
);
-- At most one linked identity per account per provider.
CREATE UNIQUE INDEX IF NOT EXISTS idx_oidc_identities_user_issuer
    ON oidc_identities(user_id, issuer);

-- Every vault the accounts database knows, under a stable identity: rules
-- and settings hang off `id`, never off a name, so a name that comes to mean
-- a different folder cannot inherit what was set for the old one.
-- `key` is the vault's name, except that the main vault is the reserved key
-- `@main` (no vault name can be it: names start with a letter or digit), so
-- renaming it with CEREBRUM_VAULT_NAME keeps its rules. `source` says where
-- the vault is configured: `main` and `env` from the settings, `runtime`
-- created from the app (its folder is `<CEREBRUM_VAULTS_DIR>/<key>`).
--
-- A row with `removed_at` set is retired. A removed runtime vault keeps its
-- name until an admin restores it (devices and MCP clients key their copies
-- and settings by vault name), and restoring clears `removed_at` on the same
-- row, so its rules come back. Any other retired row is a name that began to
-- mean a different vault: `accounts/vault_identity.py` gives the new vault
-- a new row, so it starts with no rules. `key` is unique among the rows not
-- removed, so at most one vault at a time answers to a name.
--
-- `last_root` and `last_seen_at` are the folder and the time the startup
-- last saw a main or env vault under this key. `absent_since` is set the
-- first startup the settings no longer list the vault, and cleared when
-- they list it again; the row is kept, so listing it back restores its rules
-- (same folder) or starts afresh (a different one), see `reconcile_vaults`.
-- `created_by` is the creating account of a runtime vault.
CREATE TABLE IF NOT EXISTS vaults (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    key          TEXT NOT NULL,
    source       TEXT NOT NULL CHECK (source IN ('main', 'env', 'runtime')),
    created_at   TEXT NOT NULL,
    created_by   INTEGER REFERENCES users(id),
    removed_at   TEXT,
    last_root    TEXT,
    last_seen_at TEXT,
    absent_since TEXT
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_vaults_live_key
    ON vaults(key) WHERE removed_at IS NULL;

-- An admin's rule for one account on one vault, at most one per pair. `role`
-- is a rung of the ladder, each including the ones below it; `none` keeps the
-- account out of the vault whatever the vault's default would allow.
-- Databases from before the ladder had `read`, `write` and `none` only,
-- keyed by the vault's name: auth_db.py's migration step 2 rebuilds their
-- table to this one.
CREATE TABLE IF NOT EXISTS vault_rules (
    vault_id INTEGER NOT NULL REFERENCES vaults(id),
    user_id  INTEGER NOT NULL REFERENCES users(id),
    role     TEXT NOT NULL CHECK (
        role IN ('none', 'read', 'propose', 'write', 'maintainer', 'owner')
    ),
    PRIMARY KEY (vault_id, user_id)
);

-- What everyone in a group of the identity provider may do in a vault
-- (`accounts/groups.py`). It stops at `write`, as a vault's default does.
CREATE TABLE IF NOT EXISTS group_rules (
    vault_id   INTEGER NOT NULL REFERENCES vaults(id),
    group_name TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('read', 'propose', 'write')),
    PRIMARY KEY (vault_id, group_name)
);

-- The groups an account's last sign-in with the provider named, at `signed_in_at`.
CREATE TABLE IF NOT EXISTS group_members (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    group_name TEXT NOT NULL,
    issuer     TEXT NOT NULL,
    signed_in_at TEXT NOT NULL,
    PRIMARY KEY (user_id, group_name)
);
CREATE INDEX IF NOT EXISTS idx_group_members_group
    ON group_members(group_name, issuer, signed_in_at);

-- An admin who reads a vault for some hours without a rule, or did until
-- `expires_at` (`accounts/emergency.py`). Kept a while for the vault's owners.
CREATE TABLE IF NOT EXISTS emergency_access (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    vault_id   INTEGER NOT NULL REFERENCES vaults(id),
    user_id    INTEGER NOT NULL REFERENCES users(id),
    reason     TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_emergency_access
    ON emergency_access(vault_id, user_id, expires_at);

-- The policy of one vault, at most one row per vault. A column left NULL
-- falls back to the instance default. `access_without_rule` is what an
-- account without a rule may do there; it stops at `write`, so no vault
-- hands out the maintainer or owner rung by default. `review_period_days`
-- is how long a proposal waits. The CHECK below repeats
-- `settings.DefaultAccessRole`, the one definition of what a default may
-- be: change both together (a test compares them).
CREATE TABLE IF NOT EXISTS vault_policy (
    vault_id            INTEGER PRIMARY KEY REFERENCES vaults(id),
    access_without_rule TEXT CHECK (
        access_without_rule IN ('none', 'read', 'propose', 'write')
    ),
    review_period_days  INTEGER CHECK (review_period_days >= 1)
) STRICT;

-- The vaults whose reads are logged too, and since when (`read_log.py`).
CREATE TABLE IF NOT EXISTS read_logs (
    vault_id INTEGER PRIMARY KEY REFERENCES vaults(id),
    since    TEXT NOT NULL
) STRICT;

-- What an admin changed in the app, for the instance as a whole: one row. A
-- column left NULL is "not set in the app" and falls back to the built-in
-- default; a non-blank environment variable outranks any stored value
-- (`settings_store.py`, which also reads the explicit values below).
-- `activity_retention_days` 0 keeps every entry forever, and `timezone`
-- 'server' is the server's own zone, so neither needs a NULL to say it.
CREATE TABLE IF NOT EXISTS instance_settings (
    id                      INTEGER PRIMARY KEY CHECK (id = 1),
    activity_log            INTEGER CHECK (activity_log IN (0, 1)),
    activity_retention_days INTEGER CHECK (activity_retention_days >= 0),
    timezone                TEXT,
    updated_at              TEXT,
    updated_by              INTEGER REFERENCES users(id)
) STRICT;

-- The note preferences of one vault, at most one row per vault, keyed by the
-- vault's identity like `vault_policy` (a retired identity keeps its row,
-- unreachable). Kept apart from `vault_policy`: every reader of a vault sees
-- these, its maintainers edit them, and the policy setters rewrite their
-- whole row. A column left NULL is "not set in the app".
CREATE TABLE IF NOT EXISTS vault_preferences (
    vault_id          INTEGER PRIMARY KEY REFERENCES vaults(id),
    daily_note_folder TEXT,
    templates_folder  TEXT,
    link_format       TEXT CHECK (link_format IN ('markdown', 'wikilink')),
    home_note         TEXT,
    updated_at        TEXT,
    updated_by        INTEGER REFERENCES users(id)
) STRICT;

-- Data changes that run once at startup, because they need what only the
-- running server knows (which vaults it serves, with what defaults), which
-- a migration step in auth_db.py cannot. A row means the change has run.
CREATE TABLE IF NOT EXISTS startup_backfills (
    name    TEXT PRIMARY KEY,
    done_at TEXT NOT NULL
);

-- One row: this accounts database's own identity, generated the first time
-- it is opened. Access tokens carry it as their audience, so a token another
-- Cerebrum issued -- even one sharing AUTH_JWT_SECRET -- is not accepted
-- here.
CREATE TABLE IF NOT EXISTS instance (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    audience TEXT NOT NULL
);

-- Changes to notes that wait for someone with write access (`proposals.py`).
-- `base_version` and `base_text` are the note it was made from, empty for a new
-- one. The texts go when it is accepted or withdrawn. A decided one is deleted
-- after a while.
CREATE TABLE IF NOT EXISTS proposals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    vault_id     INTEGER NOT NULL REFERENCES vaults(id),
    path         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('create', 'edit', 'delete')),
    state        TEXT NOT NULL DEFAULT 'open' CHECK (
        state IN ('open', 'accepted', 'rejected', 'withdrawn')
    ),
    user_id      INTEGER NOT NULL REFERENCES users(id),
    channel      TEXT NOT NULL,
    text         TEXT,
    base_version TEXT,
    base_text    TEXT,
    revision     INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    decided_by   INTEGER REFERENCES users(id),
    decided_at   TEXT,
    reason       TEXT
);
-- One open proposal per author and note.
CREATE UNIQUE INDEX IF NOT EXISTS idx_proposals_open
    ON proposals(vault_id, user_id, path) WHERE state = 'open';
CREATE INDEX IF NOT EXISTS idx_proposals_vault ON proposals(vault_id, state);

-- The activity log (CEREBRUM_ACTIVITY_LOG): one row per note change or admin
-- action, written after it succeeded. `token_id` is empty for a browser
-- session. `vault` and `path` are empty where they do not apply. `detail` is
-- JSON holding ids, names and old paths only -- never a token or invite, or
-- a hash of one. Rows are never edited; the daily prune deletes old ones.
CREATE TABLE IF NOT EXISTS activity (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    user_id  INTEGER NOT NULL REFERENCES users(id),
    token_id INTEGER REFERENCES api_tokens(id),
    channel  TEXT NOT NULL CHECK (channel IN ('web', 'api', 'mcp')),
    vault    TEXT,
    action   TEXT NOT NULL,
    path     TEXT,
    detail   TEXT
);
CREATE INDEX IF NOT EXISTS idx_activity_at ON activity(at);
-- Listing one vault's entries, or one account's, newest first, would scan the
-- whole table without these.
CREATE INDEX IF NOT EXISTS idx_activity_vault ON activity(vault, id);
CREATE INDEX IF NOT EXISTS idx_activity_user ON activity(user_id, id);
