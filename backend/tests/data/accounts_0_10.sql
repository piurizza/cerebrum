-- An accounts file as Cerebrum 0.10 left it, with a row in every table.
BEGIN TRANSACTION;
CREATE TABLE activity (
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
INSERT INTO "activity" VALUES(41,'2026-01-02T00:00:00+00:00',1,5,'mcp','support','edit','faq/tides.md','{"mode": "append", "text": "a\u0000b\\u0000 \ud83d\ude00 \ud800"}');
INSERT INTO "activity" VALUES(42,'2026-01-02T00:00:00+00:00',4,NULL,'web',NULL,'login',NULL,NULL);
CREATE TABLE api_tokens (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
, read_only INTEGER NOT NULL DEFAULT 0, created_by INTEGER REFERENCES users(id), expires_at TEXT, vaults TEXT);
INSERT INTO "api_tokens" VALUES(5,1,'laptop','token-5','2026-01-02T00:00:00+00:00','2026-01-03T00:00:00+00:00',NULL,1,4,'2027-01-02T00:00:00+00:00','[1, 3]');
INSERT INTO "api_tokens" VALUES(6,4,'old','token-6','2026-01-02T00:00:00+00:00',NULL,'2026-01-03T00:00:00+00:00',0,NULL,NULL,NULL);
CREATE TABLE emergency_access (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    vault_id   INTEGER NOT NULL REFERENCES vaults(id),
    user_id    INTEGER NOT NULL REFERENCES users(id),
    reason     TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
INSERT INTO "emergency_access" VALUES(1,3,4,'an outage','2026-01-02T00:00:00+00:00','2026-01-02T01:00:00+00:00');
CREATE TABLE erased_accounts (
    user_id   INTEGER PRIMARY KEY REFERENCES users(id),
    erased_at TEXT NOT NULL
);
INSERT INTO "erased_accounts" VALUES(2,'2026-01-10T00:00:00+00:00');
CREATE TABLE group_members (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    group_name TEXT NOT NULL,
    issuer     TEXT NOT NULL,
    signed_in_at TEXT NOT NULL,
    PRIMARY KEY (user_id, group_name)
);
INSERT INTO "group_members" VALUES(4,'Support team','https://idp.example','2026-01-02T00:00:00+00:00');
CREATE TABLE group_rules (
    vault_id   INTEGER NOT NULL REFERENCES vaults(id),
    group_name TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('read', 'propose', 'write')),
    PRIMARY KEY (vault_id, group_name)
);
INSERT INTO "group_rules" VALUES(3,'Support team','write');
CREATE TABLE instance (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    audience TEXT NOT NULL
);
INSERT INTO "instance" VALUES(1,'cerebrum:0123456789abcdef0123456789abcdef');
CREATE TABLE instance_settings (
    id                      INTEGER PRIMARY KEY CHECK (id = 1),
    activity_log            INTEGER CHECK (activity_log IN (0, 1)),
    activity_retention_days INTEGER CHECK (activity_retention_days >= 0),
    timezone                TEXT,
    updated_at              TEXT,
    updated_by              INTEGER REFERENCES users(id)
, token_max_days INTEGER CHECK (token_max_days >= 0)) STRICT;
INSERT INTO "instance_settings" VALUES(1,0,30,'Europe/Rome','2026-01-02T00:00:00+00:00',4,365);
CREATE TABLE invites (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash   TEXT NOT NULL,
    created_by   INTEGER NOT NULL REFERENCES users(id),
    expires_at   TEXT NOT NULL,
    consumed_at  TEXT,
    consumed_by  INTEGER REFERENCES users(id)
);
INSERT INTO "invites" VALUES(1,'invite',4,'2026-01-09T00:00:00+00:00','2026-01-02T03:04:05+00:00',2);
CREATE TABLE oidc_identities (
    issuer       TEXT NOT NULL,
    subject      TEXT NOT NULL,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    display_name TEXT,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (issuer, subject)
);
INSERT INTO "oidc_identities" VALUES('https://idp.example','sub',4,'Ada Admin','2026-01-02T00:00:00+00:00');
CREATE TABLE password_resets (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL
);
INSERT INTO "password_resets" VALUES(2,'reset','2026-01-09T00:00:00+00:00');
CREATE TABLE proposals (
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
INSERT INTO "proposals" VALUES(9,3,'faq/tides.md','edit','open',1,'mcp','new	text\n
\.
','v1','',2,'2026-01-02T00:00:00+00:00','2026-01-02T00:00:00+00:00',NULL,NULL,NULL);
CREATE TABLE read_logs (
    vault_id INTEGER PRIMARY KEY REFERENCES vaults(id),
    since    TEXT NOT NULL
) STRICT;
INSERT INTO "read_logs" VALUES(3,'2026-01-02T00:00:00+00:00');
CREATE TABLE refresh_tokens (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL,
    family_id  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
INSERT INTO "refresh_tokens" VALUES(7,4,'refresh','family','2026-02-01T00:00:00+00:00',NULL);
CREATE TABLE startup_backfills (
    name    TEXT PRIMARY KEY,
    done_at TEXT NOT NULL
);
INSERT INTO "startup_backfills" VALUES('agent_rules','2026-01-02T00:00:00+00:00');
CREATE TABLE users (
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
, responsible_user_id INTEGER REFERENCES users(id), kind TEXT NOT NULL DEFAULT 'person' CHECK (kind IN ('person', 'agent') AND (kind = 'agent' OR responsible_user_id IS NULL)));
INSERT INTO "users" VALUES(1,'agent','!no-password',0,1,'2026-01-02T03:04:05+00:00',0,NULL,4,'agent');
INSERT INTO "users" VALUES(2,'Zoë','$argon2id$zoe',0,0,'2026-01-02T03:04:05.123456+00:00',3,'2026-01-02T03:20:05+00:00',NULL,'person');
INSERT INTO "users" VALUES(4,'admin','$argon2id$admin',1,1,'2026-01-01T00:00:00+00:00',0,NULL,NULL,'person');
CREATE TABLE vault_policy (
    vault_id            INTEGER PRIMARY KEY REFERENCES vaults(id),
    access_without_rule TEXT CHECK (
        access_without_rule IN ('none', 'read', 'propose', 'write')
    ),
    review_period_days  INTEGER CHECK (review_period_days >= 1)
) STRICT;
INSERT INTO "vault_policy" VALUES(1,'read',90);
CREATE TABLE vault_preferences (
    vault_id          INTEGER PRIMARY KEY REFERENCES vaults(id),
    daily_note_folder TEXT,
    templates_folder  TEXT,
    link_format       TEXT CHECK (link_format IN ('markdown', 'wikilink')),
    home_note         TEXT,
    updated_at        TEXT,
    updated_by        INTEGER REFERENCES users(id)
, daily_heading TEXT) STRICT;
INSERT INTO "vault_preferences" VALUES(1,'journal',NULL,'wikilink','Home.md','2026-01-02T00:00:00+00:00',4,'%d %B %Y');
CREATE TABLE vault_rules (
    vault_id INTEGER NOT NULL REFERENCES vaults(id),
    user_id  INTEGER NOT NULL REFERENCES users(id),
    role     TEXT NOT NULL CHECK (
        role IN ('none', 'read', 'propose', 'write', 'maintainer', 'owner')
    ),
    PRIMARY KEY (vault_id, user_id)
);
INSERT INTO "vault_rules" VALUES(3,1,'propose');
INSERT INTO "vault_rules" VALUES(1,2,'none');
CREATE TABLE vaults (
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
INSERT INTO "vaults" VALUES(1,'','main','2026-01-01T00:00:00+00:00',NULL,NULL,'/data/vault','2026-01-03T00:00:00+00:00',NULL);
INSERT INTO "vaults" VALUES(2,'support','runtime','2026-01-01T00:00:00+00:00',4,'2026-01-04T00:00:00+00:00',NULL,NULL,NULL);
INSERT INTO "vaults" VALUES(3,'support','runtime','2026-01-05T00:00:00+00:00',4,NULL,NULL,NULL,NULL);
CREATE INDEX idx_refresh_tokens_user_id ON refresh_tokens(user_id);
CREATE INDEX idx_refresh_tokens_family_id ON refresh_tokens(family_id);
CREATE INDEX idx_refresh_tokens_token_hash ON refresh_tokens(token_hash);
CREATE INDEX idx_api_tokens_user_id ON api_tokens(user_id);
CREATE INDEX idx_api_tokens_token_hash ON api_tokens(token_hash);
CREATE INDEX idx_invites_token_hash ON invites(token_hash);
CREATE UNIQUE INDEX idx_oidc_identities_user_issuer
    ON oidc_identities(user_id, issuer);
CREATE UNIQUE INDEX idx_vaults_live_key
    ON vaults(key) WHERE removed_at IS NULL;
CREATE INDEX idx_group_members_group
    ON group_members(group_name, issuer, signed_in_at);
CREATE INDEX idx_emergency_access
    ON emergency_access(vault_id, user_id, expires_at);
CREATE UNIQUE INDEX idx_proposals_open
    ON proposals(vault_id, user_id, path) WHERE state = 'open';
CREATE INDEX idx_proposals_vault ON proposals(vault_id, state);
CREATE INDEX idx_activity_at ON activity(at);
CREATE INDEX idx_activity_vault ON activity(vault, id);
CREATE INDEX idx_activity_user ON activity(user_id, id);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('users',4);
INSERT INTO "sqlite_sequence" VALUES('refresh_tokens',7);
INSERT INTO "sqlite_sequence" VALUES('vaults',3);
INSERT INTO "sqlite_sequence" VALUES('api_tokens',6);
INSERT INTO "sqlite_sequence" VALUES('invites',1);
INSERT INTO "sqlite_sequence" VALUES('emergency_access',1);
INSERT INTO "sqlite_sequence" VALUES('proposals',9);
INSERT INTO "sqlite_sequence" VALUES('activity',99);
COMMIT;
PRAGMA user_version = 5;
