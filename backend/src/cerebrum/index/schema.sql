-- `id` is the note's rowid, made explicit so it is what the search table is
-- keyed by: an implicit rowid (a table with a TEXT primary key) may be
-- renumbered by VACUUM, an INTEGER PRIMARY KEY never is.
CREATE TABLE IF NOT EXISTS notes (
    id           INTEGER PRIMARY KEY,
    path         TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    tags         TEXT NOT NULL DEFAULT '[]',
    created      TEXT,
    updated      TEXT,
    description  TEXT,
    content_hash TEXT NOT NULL,
    mtime        REAL NOT NULL
);

-- The embedding worker lists the newest notes first (search/worker.py).
CREATE INDEX IF NOT EXISTS idx_notes_mtime ON notes(mtime);

CREATE TABLE IF NOT EXISTS links (
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,
    link_text   TEXT,
    PRIMARY KEY (source_path, target_path, link_text)
);

CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_path);

-- `[[wikilinks]]` as written. Unlike `links`, a row has no target path:
-- what a wikilink points at depends on every other note in the vault, so
-- it is resolved when read (see graph/service.py). `name_key` is the
-- normalized note name it names, so backlinks can find candidates cheaply.
CREATE TABLE IF NOT EXISTS wikilinks (
    source_path TEXT NOT NULL,
    target      TEXT NOT NULL,
    name_key    TEXT NOT NULL,
    link_text   TEXT
);

CREATE INDEX IF NOT EXISTS idx_wikilinks_name ON wikilinks(name_key);
CREATE INDEX IF NOT EXISTS idx_wikilinks_source ON wikilinks(source_path);

-- Each row's rowid is its note's `notes.id` (index version 5): a save or
-- delete reaches its search row by rowid, where FTS5 can only find a path by
-- scanning the whole table, and the note is found by the same number. There
-- is no path column: join to `notes` for it.
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    title,
    body,
    tokenize='porter'
);

CREATE TABLE IF NOT EXISTS tasks (
    source_path TEXT NOT NULL,
    line        INTEGER NOT NULL,
    checked     INTEGER NOT NULL,
    text        TEXT NOT NULL,
    -- Index version 9.
    in_progress INTEGER NOT NULL DEFAULT 0,
    heading     TEXT,
    indent      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source_path, line)
);

-- The frontmatter, one row for each value (index/properties.py): lower-cased,
-- and also as a number and as a day where it reads as one. `text` is NULL for a
-- long text. `written` is the value with its own capitals, to show.
CREATE TABLE IF NOT EXISTS properties (
    source_path TEXT NOT NULL,
    key         TEXT NOT NULL,
    text        TEXT,
    number      REAL,
    day         TEXT,
    written     TEXT
);

CREATE INDEX IF NOT EXISTS idx_properties_key ON properties(key, text);
CREATE INDEX IF NOT EXISTS idx_properties_source ON properties(source_path);

-- Files whose frontmatter or text can't be read as it should. Such a note is
-- indexed all the same, from what can be read of it; one the server can't open
-- at all has only this row. The row goes when the file is indexed well or is
-- gone.
CREATE TABLE IF NOT EXISTS note_problems (
    path       TEXT PRIMARY KEY,
    error      TEXT NOT NULL,
    first_seen TEXT NOT NULL
);

-- One embedding per note. `content_hash` is the note's hash the vector was
-- made from, `model` names the model id, revision and dimension. A NULL
-- `vector` marks a note whose embedding failed: it is skipped until the note
-- changes. A plain table, not a sqlite-vec virtual table, so it can live here
-- without loading an extension first.
CREATE TABLE IF NOT EXISTS note_vectors (
    path         TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    model        TEXT NOT NULL,
    vector       BLOB
);

-- The moves of notes made here lately (own_moves.py).
CREATE TABLE IF NOT EXISTS own_moves (
    old TEXT NOT NULL,
    new TEXT NOT NULL,
    at  REAL NOT NULL,
    PRIMARY KEY (old, new)
) WITHOUT ROWID;

-- Those of them whose links in other notes may not be rewritten yet.
CREATE TABLE IF NOT EXISTS unfinished_moves (
    old TEXT NOT NULL,
    new TEXT NOT NULL,
    at  REAL NOT NULL,
    PRIMARY KEY (old, new)
) WITHOUT ROWID;

-- The word index of a large vault (word_index.py): which folder it is in, and how
-- often that was written. No row without one.
CREATE TABLE IF NOT EXISTS word_index (
    name       TEXT NOT NULL,
    version    INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    ready      INTEGER NOT NULL,
    slack      REAL NOT NULL,
    average    REAL NOT NULL
);

-- The notes it doesn't have yet as they are now. `number` tells one change of a
-- note from the next. Two statements, as REPLACE in a trigger does what the
-- statement that fired it says about conflicts.
CREATE TABLE IF NOT EXISTS word_changes (
    note_id INTEGER PRIMARY KEY,
    number  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_word_changes_number ON word_changes(number);

CREATE TRIGGER IF NOT EXISTS word_change_added AFTER INSERT ON notes
WHEN EXISTS (SELECT 1 FROM word_index)
BEGIN
    UPDATE word_changes SET number = (SELECT max(number) + 1 FROM word_changes)
    WHERE note_id = new.id;
    INSERT INTO word_changes
    SELECT new.id, (SELECT coalesce(max(number), 0) + 1 FROM word_changes)
    WHERE NOT EXISTS (SELECT 1 FROM word_changes WHERE note_id = new.id);
END;

CREATE TRIGGER IF NOT EXISTS word_change_updated AFTER UPDATE OF title ON notes
WHEN EXISTS (SELECT 1 FROM word_index)
BEGIN
    UPDATE word_changes SET number = (SELECT max(number) + 1 FROM word_changes)
    WHERE note_id = new.id;
    INSERT INTO word_changes
    SELECT new.id, (SELECT coalesce(max(number), 0) + 1 FROM word_changes)
    WHERE NOT EXISTS (SELECT 1 FROM word_changes WHERE note_id = new.id);
END;

CREATE TRIGGER IF NOT EXISTS word_change_removed AFTER DELETE ON notes
WHEN EXISTS (SELECT 1 FROM word_index)
BEGIN
    UPDATE word_changes SET number = (SELECT max(number) + 1 FROM word_changes)
    WHERE note_id = old.id;
    INSERT INTO word_changes
    SELECT old.id, (SELECT coalesce(max(number), 0) + 1 FROM word_changes)
    WHERE NOT EXISTS (SELECT 1 FROM word_changes WHERE note_id = old.id);
END;
