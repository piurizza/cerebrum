-- What the server processes have to tell each other for a while. UNLOGGED: quick to
-- write, and empty after a crash of the database, which costs nothing here.

-- Wrong passwords (accounts/throttle.py). The key is a digest of who made them.
CREATE UNLOGGED TABLE wrong_passwords (
    key          bytea PRIMARY KEY,
    count        integer NOT NULL,
    last         timestamptz NOT NULL,
    -- When the one before the last was, to take the last back.
    before       timestamptz NOT NULL,
    forgotten_at timestamptz NOT NULL
);
CREATE INDEX wrong_passwords_forgotten ON wrong_passwords (forgotten_at);

-- Reads that were logged just now (read_log.py). The key is a digest of the read.
CREATE UNLOGGED TABLE lately_read (
    key bytea PRIMARY KEY,
    at  timestamptz NOT NULL
);
CREATE INDEX lately_read_at ON lately_read (at);
