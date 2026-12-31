# Cerebrum — Design Spec

This document is the reference for cerebrum's design decisions and the
reasons behind them. Code should conform to this spec; if the two disagree,
update this file as part of the change, not after.

How to install, configure and use Cerebrum is in the documentation site
(source in [`website/docs/`](website/docs/)): every environment variable is in
the [configuration reference](website/docs/reference/configuration.md), and
each feature's behaviour and limits are on its page under
[`website/docs/features/`](website/docs/features/).

## 1. Product vision

Cerebrum is a personal "second brain" — an Obsidian-style note-taking app
with three non-negotiable properties:

- **Every note is a plain `.md` file on disk.** The filesystem is the
  source of truth, not a database. You can always read, edit, back up, or
  migrate away from cerebrum with nothing more than a text editor.
- **Notes cross-reference each other with standard markdown links by
  default** (`[text](relative/path.md)`). This keeps notes readable and
  portable in any plain markdown renderer, at the cost of slightly more
  verbose linking. Obsidian's `[[wikilinks]]` are understood everywhere
  links matter (graph, backlinks, preview, renames), so an imported
  Obsidian vault arrives linked, and a vault can opt into *writing* them
  (`CEREBRUM_LINK_FORMAT=wikilink`, or the vault's Link format preference
  in Settings). Existing links are never converted
  between the two forms.
- **The graph of links between notes is visualized and traversable**, like
  Obsidian's graph view — nodes are notes, edges are links.

Cerebrum is a **self-hosted web app**: one backend + one web frontend,
deployed once and accessed from any device's browser. "Cross-device sync"
is achieved simply by every device pointing at the same server — there is
no CRDT, offline-first sync engine, or per-device local copy. This is a
deliberate simplification; see [Known Gaps](#10-known-gaps--future-work).

Cerebrum stays a personal second brain first. The same server can also be
shared memory for a small organization's people and AI agents: vaults per
team, access per account and per vault, agent accounts and read-only
tokens (see [Access](#access)). All of it is opt-in: an install that
uses none of it behaves as before, with nothing new to configure.

## 2. Storage model

- Notes live under a **vault directory**, configured via
  `CEREBRUM_VAULT_PATH` (default `./vault` in dev, `/data/vault` in Docker).
- The vault is a plain directory tree of `.md` files and their attachments.
  Nothing about its structure is proprietary.
- <a id="trash"></a>**A deleted note goes to the trash.** A delete renames the
  note and its attachments folder to `.trash/<UTC time>/<original path>`, the
  time as `20261225T103000Z` (no colon: Windows allows none in a name), with
  `-2` and so on for more deletes in one second. The time is in the path, so the
  trash needs no database and survives an index rebuild. Nothing is parsed or
  rewritten, so a restore, the same rename backwards, gives back the same bytes,
  and links to the note work again. A restore is refused when the original path
  is taken, or when an attachments folder there has another file of the same
  name. Moving a trashed note is a restore, and can only go to its original
  path; a move would rewrite its own links. After `CEREBRUM_TRASH_RETENTION_DAYS`
  (30; 0 deletes for good at once) a job, at startup and daily, removes the time
  folder. It touches only folders whose name is exactly such a time, never
  follows a link, and skips a read-only vault. Reading or listing the trash,
  restoring and purging need write access: who could only read should not go on
  reading what was deleted. A purge is REST only, not an MCP tool.
  In the web app, Settings has a Trash tab for whoever may write to a vault,
  with Restore and, after a question, Delete for good.
- **Times are stored in UTC and shown in local time.** Every moment the server
  saves is UTC: `created` and `updated`, the trash, the history, the activity
  log, sessions and tokens. The browser converts them to the reader's time zone.
  Two things are not moments. A calendar day (a daily note, the day a task was
  ticked) is the day where the person is: the browser's, or the time zone in
  Settings for MCP. A date somebody typed into a note stays as written.
- <a id="history"></a>**History is in the database**, off
  unless `CEREBRUM_HISTORY` or a vault's `history` key turns it on, and never
  for a read-only vault: `histories` and `note_versions`. One row is what
  one change did to one note: who (the account's id, never a name or an address),
  through what, when, and the text. It goes by the vault's key, as the access
  rules do, so a name that comes to mean another folder doesn't show what was in the
  old one. It refers to no account, so it outlives them. The file that 0.9 and 0.10 kept beside the index
  (`<index file>-history/history.sqlite3`) is copied once, when a vault's history
  first starts, with its numbers and cursors.
  - **A save writes its version itself**, under the lock of the note's file, so
    order and authors are right when two callers save one note, and a killed
    server loses no version of a save it confirmed. A failure is logged, never
    fails a save, and shows as `failed` in the server's status; the next scan
    records what was missed.
  - **A text is kept as its difference from the version before**, by itself after
    50 such steps, and with its hash, so that damage is found and not served. A
    damaged version doesn't stop the ones after it.
  - **Other programs' changes** are found by a scan at start and every
    `WATCHER_BACKSTOP_INTERVAL_SECONDS`, and recorded as `outside`. A save that
    is about to replace such a version records it first.
  - **Retention** (`CEREBRUM_HISTORY_RETENTION_DAYS`, 365; 0 keeps all) drops,
    daily, the versions that were replaced or deleted before that. A later one
    built on a dropped one gets its whole text first. What was dropped can
    stay in PostgreSQL's files until it uses the space again. A purge from the
    trash leaves the versions until then, so a mistaken one can be undone.
  - **A note's history follows it through moves**, and stops where another
    note had left the path. So the versions of a deleted note are out of reach
    once another note was moved to its path.
  - **Why not git**, which an earlier draft used: it is as fast and as small, but
    needs its own program, a journal before it, a second index to say which change
    touched which note, and more memory, and is built to forget nothing.
  - **Reading a version needs write access**, as the trash does: it can hold
    what was removed since. A restore is a save of the old text, with a version
    check, so it is a version itself. Whoever may write also sees the names of
    the accounts that changed a note, which the list of accounts (owners and
    admins only) otherwise keeps from them. No MCP tool reads the history. The app's
    History dialog compares a version with the note as it is; Settings, Trash
    also lists the deleted notes that only the history has. The service worker
    keeps no version for offline use, or removed text would stay in browsers.
  - **The change feed** (`GET /changes`) gives the rows in their order, so a
    poller misses nothing: whoever adds a version locks its history until it is
    saved, so no number shows up after a higher one. Only a change that was still being made can come twice:
    its last version replaces the one told. A cursor names a row and is
    signed with a secret made at each start of the server: a reader can't make
    one up to see the names of notes deleted before, and one from before an older
    backup was put back is refused. `changed_since` on the lists stays what it is,
    a filter by file date.
  - Attachments are left out: they would inflate it. Removing a vault in the app
    keeps its history, as it keeps its notes.
- **Hidden files and folders are not notes.** Anything whose path has a
  dot-prefixed segment (`.git/`, `.obsidian/`, `.trash/`, `.hidden.md`) is
  never indexed, listed, searched, graphed or offered over MCP, the same
  rule wikilinks already follow. A note can still be read and deleted by its
  explicit path. A save, append, edit, upload or move to a hidden path is
  refused with the reason, since the note would vanish from every list. Only a
  delete puts one there, in `.trash/` (see above). Files put there by another
  program are left alone.
  Under `.cerebrum/`, which holds the server's own files, no note can be read
  either.
- A new note's path can't hold a backslash or a control character. A file that
  already has one in its name can still be edited, and renamed.
- A `.md` symlink that resolves outside the vault is ignored; one
  that resolves inside it works like the file it points at.
- A note's pasted images live in a sibling folder named
  `<note-stem>.attachments/` (dot-suffixed to avoid colliding with a
  same-named content folder some vaults use). It travels with the note:
  moving or renaming the note relocates the folder, deleting the note
  moves it to the [trash](#trash). See [Attachments](#attachments) in the feature roadmap.
- A derived, disposable **index** lives at `<vault>/.cerebrum/index.sqlite3`
  (configurable via `CEREBRUM_INDEX_PATH`). It exists purely for fast
  queries (listing, backlinks, graph, search) and can be deleted and
  rebuilt from the vault at any time with no data loss. It must be on a disk
  of the machine the server runs on, not in a network folder: its connections
  share memory (see [Reading and writing](#reading-and-writing)). A vault of 2,000
  notes or more also has a folder beside that file, `index.sqlite3-words`, just as
  derived (see [Ranking in a large vault](#ranking-in-a-large-vault)).
- **Accounts, sessions and API tokens** live in a PostgreSQL database (16 or
  newer, `CEREBRUM_DATABASE_URL`), the accounts database. Unlike the index it is
  not derived: back it up. Compose runs one beside the backend, unless that
  variable names another server. It also holds invites
  and the links between accounts and identities at an OpenID Connect
  provider (`oidc_identities`: issuer plus subject). An account created
  through the provider has no password; its `password_hash` holds a fixed
  marker that no password matches. Per-account vault access lives there too
  (`vault_rules`, see [Access](#access)). Changes to its
  tables are the numbered files in `database/migrations/`, which the server runs
  once each at startup, in one transaction. A server that finds the accounts file
  of 0.9 or 0.10 (`auth.sqlite3`) and no accounts in the database copies them, in
  one transaction that is dropped if a table's row count differs, and never
  changes the file. It notes that in `auth.sqlite3.copied` beside it, and then
  refuses to start on an empty database: old accounts must not come back unasked.
- **Read-only mode** (`CEREBRUM_VAULT_READ_ONLY=true`) serves a vault some
  other tool owns -- a git checkout a cron keeps pulled, a synced folder, an
  Obsidian vault edited elsewhere -- without ever writing to it. Startup
  refuses an index, or the accounts file of 0.10, inside the vault (SQLite's side
  files would still be writes), and does not create a missing vault folder.
  Every write path is closed twice: the REST and MCP layers refuse it, and
  the note and attachment write functions themselves raise as a backstop.
  Read-only is per vault: an extra vault sets it with its own `read_only`.
- **Several vaults.** The main vault (`CEREBRUM_VAULT_PATH`) can be joined
  by extra vaults listed in `CEREBRUM_VAULTS`, a JSON list of
  `{name, path, read_only?, index_path?, daily_note_folder?,
  templates_folder?, link_format?, home_note?, daily_heading?}` (unknown keys are refused). A key set
  here locks that field for that vault in the app. An omitted
  optional key follows the main vault's environment value unless a value is
  stored for the vault in the app (see
  [Settings in the app](#settings-in-the-app)), except `home_note`, which
  is never inherited (a note path means nothing in another vault); `index_path` defaults to
  `<path>/.cerebrum/index.sqlite3`, the main vault's own rule. The main vault
  is named by `CEREBRUM_VAULT_NAME` (default `default`) and keeps
  `CEREBRUM_INDEX_PATH` and the place where 0.10 kept the accounts
  (`<main vault>/.cerebrum/auth.sqlite3`): there is one accounts database for
  every vault. `Settings.vault_configs()` builds the registry, main vault
  first, and the lifespan gives each vault its own index connection, file
  watcher and backstop rescan (`VaultRuntime` in `vaults.py`, kept in
  `app.state.vaults` by name). Time zone, attachment size and watcher timing
  stay global. Startup refuses, naming the vault: a name that isn't
  `[a-z0-9][a-z0-9_-]{0,63}` or is used twice (the main vault's included),
  folders that are the same or nested, two vaults sharing an index file, an
  index that is the accounts file of 0.10, any vault's index inside another
  vault's folder (its own is fine; this covers the main vault's
  `CEREBRUM_INDEX_PATH` inside an extra vault), and a read-only vault holding any
  index or the accounts file of 0.10 (so a read-only extra vault must set
  `index_path`). After each vault's startup scan, startup also refuses two
  vaults whose folders are one folder, or nested, on disk (compared by
  `st_dev`/`st_ino`, which catches bind mounts of `~/notes` and
  `~/notes/work` at unrelated container paths; a folder deleted during the
  scan is skipped). An extra vault served unavailable (below) has no scan,
  so its folder, when present, is walked for folder ids alone, with the
  scan's rules for hidden folders. Only the main vault's missing folder is created, when
  writable, at startup and again by a write that finds it gone, as a
  single-vault install always has; any other missing folder is not: that
  vault serves nothing, its writes are refused (REST 503, MCP tool error,
  `read_only.py`'s net) and it isn't watched. Every process looks for the folder
  once a second, and starts the vault over when it appears. When its
  index would live inside the missing folder, it is kept in memory instead.
  A path that exists but isn't a folder counts as missing. An extra vault
  whose index can't be opened or built at startup (an unwritable index
  folder, a corrupt file) doesn't stop startup: an error naming it is
  logged, and it is served unavailable until a restart -- empty, from an
  in-memory index, with `ok: false`, writes refused (REST 503, MCP tool
  error) with a message of their own that points to the server log rather
  than the folder-missing one, and no watcher or backstop. The main vault's
  failure still stops startup.
  With
  `CEREBRUM_VAULTS` unset, behavior, addresses and storage are those of a
  single-vault install.
- **Runtime vaults.** With `CEREBRUM_VAULTS_DIR` set (a folder inside the
  container; Docker installs mount a host folder there), an admin creates a
  vault by name while the server runs. Each is one row of `vaults` (`source = 'runtime'`, with
  `created_at`, `created_by` and `removed_at`) in the accounts database, kept in
  `app.state.vaults` beside the env vaults (`source: "runtime"` against
  `"env"`; `runtime_vaults.py`, `vault_registry.py`). Its folder is
  `<base>/<name>`, created empty or, when it exists, adopted as it is; its
  index is `<base>/<name>/.cerebrum/index.sqlite3`; it is always writable and
  follows the main vault's link, daily-note and templates variables until
  preferences are stored for it. The folder
  must be its own: not a symlink, directly inside the resolved base folder,
  and neither the same as, nested with, nor sharing a bind-mounted tree with
  another vault's folder or index or the accounts file of 0.10. A failed check
  refuses a create or restore (409); at startup it serves that vault
  `unavailable` with a reason instead of failing startup, and startup refuses
  a base folder that overlaps another vault, an index or the accounts
  file of 0.10. Create, remove and restore hold one lock, across the server's processes, from
  copying the registry to assigning it, and the registry is replaced, never mutated. A
  new vault is listed at once as `indexing` and its index is built in the
  background; writes are accepted meanwhile. Removal sets `removed_at`, ends
  access (404), stops the vault's watcher, backstop and rebuild, and keeps the folder
  with its index (another process may have it open; SQLite can crash a process whose
  file is deleted under it), the `vault_rules` rows and the name: a
  removed name can't be created again (409, with a hint to restore it).
  Restore clears `removed_at` on the same row (so the same vault id), creates the folder empty if it is gone, and
  starts the vault like a create, with its rules in effect again. An unmounted
  base folder in a container is reported (`vaults_dir_not_mounted`) because
  the vaults are lost when the container is recreated. Env vaults are
  unchanged and can't be removed in the app. A downgraded server ignores the
  table and doesn't serve runtime vaults.

## 3. Note format

YAML frontmatter, all fields optional:

```markdown
---
title: My Note Title
tags: [project, idea]
created: 2026-07-31T10:00:00Z
updated: 2026-07-31T10:00:00Z
---

# Body in standard markdown

See [Related Note](../other-folder/related-note.md) for more.
```

Only a leading block of YAML keys (or an empty one) between `---` lines is
front matter (`notes/frontmatter_block.py`). A block that holds text, a list
or a number, such as a line between two rules, is the start of the note's
text, and so are TOML and JSON blocks. One that isn't valid YAML needs repair
(section 4) when a line in it looks like `key: value`, and is text otherwise.

- `title` — defaults to the filename (without `.md`) if absent.
- `tags` — list of strings, defaults to `[]`. A value that is not a list
  counts as no tags. Saves never write this key: it stays as the note has
  it, and a note without it gets none.
- `created` — ISO-8601 UTC, set once on first write if absent. A save whose
  text has none keeps the date of the note it replaces.
- `updated` — ISO-8601 UTC, **always set by the backend** on every `PUT`,
  overriding any client-supplied value (server-authoritative, to avoid
  clock skew across devices).
- No `id`/`uid` field — **the note's path, relative to the vault root, is
  its canonical identity.** With several vaults, a note is identified by
  its vault plus that path.
- Any other key (e.g. Obsidian's `aliases`, `cssclasses`, custom
  properties) is kept as it is on every save, move and link rewrite. A
  note without a `title` key keeps having none, so its title keeps
  following the file name.
- **A save edits the note's text and changes only what Cerebrum owns**
  (`notes/frontmatter_edit.py`): the value of `updated`, `created` when it is
  missing, `title` on a rename that passes one, and the links a move
  rewrites. A key the note lacked goes last. Comments, quoting, list style
  and blank lines stay. The result is parsed and must hold every other key
  as before; if it doesn't, or a key can't be found safely (a one-line
  `{...}` block, a key that appears twice, a value over several lines), that save writes the block anew with a YAML dumper, which keeps
  keys, order and values only, and logs a warning. A save never fails for
  this.
- **A link rewrite is not a save.** When a move or rename changes the links
  in a note, `updated` changes if the note has that key, and nothing is
  added: no key and no block.
- Every reader sees LF line endings and no byte order mark. A save writes
  back the file's own: CRLF when most of its lines end that way, and the
  mark if it had one. The file always ends with a newline.

### Link resolution rule

Any inline markdown link `[text](target)` is a graph edge if `target`,
resolved relative to the *linking file's own directory*, points to a path
ending in `.md` inside the vault. Links to external URLs (`http://`,
`https://`, `mailto:`) or non-`.md` targets (images, attachments) are left
untouched in the file but ignored for graph purposes.

The target is read as CommonMark writes it: a path with spaces is either
percent-encoded (`[x](My%20Note.md)`) or wrapped in angle brackets
(`[x](<My Note.md>)`), and percent-escapes are decoded before resolving. A
bare space ends the destination, so `[x](My Note.md)` is not a link, in any
renderer. When Cerebrum writes a target -- the `[[` picker, a pasted image,
a link rewritten after a rename -- it percent-encodes only the characters
that would break the link (space, `#`, `%`, parentheses, angle brackets,
square brackets, `\`, `"`) and keeps accented letters readable; a rewritten
link keeps its own style (angle brackets stay angle brackets, unless the new
path holds `#` or `%`) and any title. Link syntax inside code blocks and
inline code is an example, not a link: it is neither indexed nor rewritten,
as with wikilinks. The
backend (`notes/parser.py`) and the preview (`frontend/src/lib/noteContent.ts`)
both run the cases in `fixtures/markdown-link-targets.json`.

Links never cross vaults. Each vault's index resolves links, markdown and
wikilinks alike, among its own notes only, so the same target names a note
in the linking note's vault or nothing.

A link may point to a `.md` path that doesn't exist yet — this is a valid
"broken link" / unresolved reference, same as Obsidian, and is preserved
in the index (see below).

### Wikilinks

`[[Note]]`, `[[Note|shown text]]`, `[[Note#Heading]]`, `[[folder/Note]]`
and `![[Note]]` are graph edges too, except inside code. A wikilink names
a note by **file name** (never by title), ignoring case and a trailing
`.md`:

- When several notes share the name, the one in the linking note's
  folder wins, then the shortest path (fewest folders, then fewest
  characters), then alphabetical order.
- A target with folders (`[[folder/Note]]`) must match the whole
  vault-relative path, or its end. A leading `/` (`[[/Note]]`) means the
  exact path from the vault root.
- Notes in hidden folders (`.trash/`, `.obsidian/`) are never matched (and
  are not indexed at all, see [Storage model](#2-storage-model)).
  Relative targets (`[[../Note]]`) are unsupported and stay unresolved.
- `[[#Heading]]` links within the same note; a heading opens the note at
  its top.
- A target ending in a file extension such as `.png` or `.pdf` is an
  attachment, not a note: `![[photo.png]]` shows the image (found by name
  anywhere in the vault outside hidden folders), and no graph edge is made.

Because what a wikilink points at depends on every other note, the index
stores wikilinks as written (`wikilinks` table) and resolves them when the
graph or backlinks are read; an unresolved one is a ghost node named
`<target>.md`. The backend (`notes/wikilinks.py`) and the preview
(`frontend/src/lib/wikilinks.ts`) implement the same rules and both run
the cases in `fixtures/wikilink-resolution.json`.

When a note is renamed or moved (in the app or on disk), every wikilink
keeps pointing at the note it pointed at before: one that would now miss
it, or would now be captured by the moved note, is rewritten to the
shortest target that reaches the right note, keeping its alias, heading
and `!`. Links that still resolve are left exactly as written. A folder
renamed on disk is replayed one note at a time, so a link may gain its
folder (`[[Spec]]` -> `[[B/Spec]]`) while still reaching the same note.
Exceptions, where the link is left as written: a note moved into a hidden
folder (no wikilink can reach it there; links naming it work again once
it comes back, and a note leaving a hidden folder takes them back), and a
target whose path holds `#`, `|`, `[` or `]`, which a wikilink can't
carry.

## 4. Index/cache architecture

SQLite, schema at `backend/src/cerebrum/index/schema.sql`:

```sql
CREATE TABLE notes (
    id           INTEGER PRIMARY KEY,  -- stable: VACUUM never renumbers it
    path         TEXT NOT NULL UNIQUE, -- relative path from vault root
    title        TEXT NOT NULL,
    tags         TEXT NOT NULL DEFAULT '[]',  -- JSON array
    created      TEXT,
    updated      TEXT,
    description  TEXT,              -- frontmatter `description`
    content_hash TEXT NOT NULL,     -- sha256 of file bytes
    mtime        REAL NOT NULL
);
CREATE INDEX idx_notes_mtime ON notes(mtime);

CREATE TABLE links (
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,      -- normalized relative path; need not exist
    link_text   TEXT,
    PRIMARY KEY (source_path, target_path, link_text)
);
CREATE INDEX idx_links_target ON links(target_path);

CREATE TABLE wikilinks (
    source_path TEXT NOT NULL,
    target      TEXT NOT NULL,      -- as written, resolved when read
    name_key    TEXT NOT NULL,      -- normalized note name it names
    link_text   TEXT
);
CREATE INDEX idx_wikilinks_name ON wikilinks(name_key);
CREATE INDEX idx_wikilinks_source ON wikilinks(source_path);

-- Each row's rowid is its note's `notes.id`; join to `notes` for the path.
CREATE VIRTUAL TABLE notes_fts USING fts5(
    title, body, tokenize='porter'      -- title holds title + description
);

CREATE TABLE tasks (
    source_path TEXT NOT NULL,
    line        INTEGER NOT NULL,   -- 1-based line in the raw file, frontmatter included
    checked     INTEGER NOT NULL,
    text        TEXT NOT NULL,      -- after the checkbox, done marker included
    PRIMARY KEY (source_path, line)
);

CREATE TABLE note_vectors (
    path         TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,     -- the note's hash the vector was made from
    model        TEXT NOT NULL,
    vector       BLOB               -- NULL marks a failed embedding
);
```

- `target_path` has **no foreign key** — broken links are valid data,
  validated in application code, not the schema.
- <a id="properties"></a>`properties` (index version 8) has a row for each
  value in a note's frontmatter: a list gives one per item, a key inside another
  is `outer.inner`. A key is lower-cased with `-` for its spaces, a value is
  lower-cased text (none over 200 characters, but the key still counts), and also
  a number and a day where it reads as one; a time with an offset counts on its
  UTC day. An empty value gives no row. YAML can refer to itself, so a note gives
  500 values at most, 8 levels deep. There is no schema: a typo makes a new key,
  which Settings shows with its count. `key:value` in a search is a filter only
  when the index has the key (one of the vaults, for a search over several), or a prompt with `error:timeout` or an address in
  it would find nothing. `key:*` always is one. `title:` and `description:` never are,
  since a filter needs the whole value. A value is indexed as YAML reads it, so
  the one in a query is read the same way (`yes`, `10:30`).
- `notes_fts` is keyed by `notes.id` (index version 5), so a save or delete
  reaches a note's search row by rowid instead of scanning the table. An
  index made without `notes.id` (0.7.x and earlier) is dropped when it is
  opened and rebuilt from the notes by the next scan.
- `tasks.line` counts lines of the file as it is on disk, frontmatter
  included, so it is the line a task write names. It used to count from the
  body after the frontmatter; the indexer's schema backfill version (3)
  forces one full rescan on upgrade to renumber existing rows.
- `[/]` is an open task in progress (`in_progress`). `heading` is the text of the
  nearest ATX heading above a task, outside code blocks, and `indent` the columns
  before its bullet, a tab reaching the next multiple of four. All three came with
  index version 9. `POST /tasks/done` with `done: false` and `in_progress: true`
  on a ticked task writes `[/]`, so that taking a tick back restores the box; it
  changes nothing on an open one.
- A ticked task's done date is the `✅ YYYY-MM-DD` marker the Obsidian Tasks
  plugin writes at the end of the line (before any `^block-id`). It stays in
  `tasks.text`; `tasks/markers.py` is the one place that reads or writes it,
  and the task routes return it split out as `done_date`.

**Rebuild strategy:** full vault rescan (walk, skipping hidden folders and
out-of-vault symlinks, hash, upsert changed rows, delete rows for removed
files, including any note indexed before hidden folders were skipped) on backend startup via a FastAPI lifespan
hook, plus a periodic backstop rescan on the same logic while the app is
running. Incremental single-file upsert on every `PUT`/`DELETE` note
request, and on every filesystem change a background watcher observes
directly (vim, sync tools, etc. -- see the `WATCHER_*` settings in the
[configuration reference](website/docs/reference/configuration.md)). The `.md` file is always written first; the index is
best-effort and self-heals via the next rescan if it ever drifts.

**Backup:** `python -m cerebrum.backup` writes a `tar.gz` to standard output while the
server runs: every vault, each table of the database (all as of one moment, as `COPY`
writes it) and each history as a consistent copy, made in a temporary file first. A file is read whole before it goes
into the archive, and again when it changed meanwhile; the folders are read again until
nothing in them is new, so that a note moved during the copy is there. Without the search
index and `.env`. It ends with 1 and says
what is missing when something can't be read.

**Restore:** `python -m cerebrum.restore` reads such an archive from standard input and
fills the database in one transaction: it makes the tables at the version the backup has,
copies the rows with the triggers off, and sets the sequences, whose last values are in
`sequences.txt`, so that no number is given out twice. The next start brings an older
backup up to date. It refuses while a server is connected, and over accounts or histories
unless `--replace` is given. Notes are only unpacked, by whoever restores them.

**Notes that need repair:** a note whose front matter can't be parsed, or
whose bytes aren't UTF-8, is indexed from what can be read of it (body text,
file name as title, no tags or dates) and gets a row in `note_problems` with
the error, logged once per error. A file the server may not open gets the row
alone, keeps what the index had of it, and is tried again at each rescan. The row goes when the file indexes
cleanly or is gone. `GET /note-problems` lists them, at most 500 at a time;
`GET /vaults` and `list-vaults` count them. Reading a note with broken front
matter answers its text with the error in `problem`, so it can be repaired; a
write whose result can't be parsed is still refused, and so is reading a file
that isn't UTF-8.

### Reading and writing

Every use of an index goes through two blocks (`index/index_file.py`):

- **`index.reading()`** gives a connection of its own, so reads run beside each
  other and beside a write, in one server process or several. What is read in the
  block is from one moment. For each index a process runs as many at once as the
  machine has cores (at least 4); the others wait in the order they came.
- **`index.writing()`** is one transaction. One runs at a time, over all
  processes; it waits up to 5 seconds for one of another process.

SQLite reads without holding Python's lock, which is what makes this worth it: on 4
cores one process answers about twice as many searches a second as with one
connection behind a lock. It is lost again when rows are fetched one by one, as each
fetch gives Python's lock away and queues for it. So a list comes as one piece of JSON
(`read_rows`).

Around those reads a search is mostly Python, which runs one thread at a time, and
threads that fight over it lose more than the reads gain. So in a server with one
process at most two searches or recalls run at once (`search/turns.py`): with eight
agents and queries of three words on average it answers about 1.5 times as many a second
as without. A search that takes over 10 ms, or waits for the embeddings endpoint, stops
counting, so quick ones needn't wait for it. With several processes there are no turns:
new connections go to the process that is free first, and one that takes turns was free
enough to get nearly all of them.

The embedding worker is told of a note after its block has ended: told
earlier, it would look before the note is there to see, and go back to sleep.

### Saving in several processes

What one save must keep out, it keeps out in every process of the server, on one
machine:

- **One writer at a time for a note** (`notes/file_lock.py`): within a process a lock
  for each path, and between processes one of the operating system. All share an empty
  file, `notes.lock` in the folder of `CEREBRUM_AUTH_DB_PATH`, and a path is one byte of it. The
  system drops what a process held when it ends or is killed. It takes about 2
  microseconds. These locks (`F_OFD_SETLKW`) are Linux's; elsewhere the server runs as
  one process. The file must stay while the server runs. PostgreSQL's advisory locks would hold a connection for each save.
- **Deciding a proposal** takes such a lock for its vault, and the note's after it.
- **The index never goes back to an older text.** A save writes the file, then its rows.
  Of two saves the first can come to its rows last. So the file is looked at again
  inside the write, and read again when it has changed since.
- **Moves made here** are noted in the vault's index for ten minutes, for the process that
  watches the folder. Where the index can't take one, this process remembers it.
- **Wrong passwords and reads logged lately** are in PostgreSQL, in two `UNLOGGED` tables:
  quick to write, and empty after a crash of the database. Their keys are digests, so no
  address or name is kept there as it is.
- **Settings and the list of vaults** are held in each process. The database counts their
  changes (triggers, `instance.changes`), and each request reads that count in the
  statement that looks up its credential. A process that is behind takes over the
  settings, opens new vaults and closes removed ones before the request goes on
  (`following.py`), so a change holds everywhere for the next request. `LISTEN` would
  hold a connection and leave a moment in between. A process nobody asks looks every
  second.

### What one of the processes does

`serve.py` starts as many processes as `CEREBRUM_PROCESSES` says, on one port, and
uvicorn starts one again that ends. With 16 agents that search 1,500 or
22,000 notes, on 4 cores that also run PostgreSQL and the agents, four processes
answer about three times as many searches a second as 0.10 did in its one.

Whatever is said, it starts one when an index, `CEREBRUM_VAULTS_DIR` or `notes.lock` is
on a disk of a kind that isn't known to show one process the other's writes to mapped
memory at once (`/proc/self/mountinfo`): SQLite's write-ahead log needs that, and folders
that Docker Desktop shares, network folders and FUSE don't promise it. An index that is
found damaged, by any query or by the check at the start (`PRAGMA quick_check`), is
deleted, and `reopen_vaults` builds it from the notes again.

Watching the folders, building the indexes, the vectors and the word indexes, scanning
for the history, and clearing up are done by one of them (`duties.py`): the first to
take the lock "duties" in `notes.lock`, which it has until it ends. The others try once
a second, so when it is killed another takes over and scans every folder again. No
setting names it, and nothing needs to be told to the others.

- It looks at SQLite's `data_version` of each index once a second, to learn that another
  process saved something that needs a vector.
- What the others have to say of a vault, they see in the index (whether it is built
  yet) and in two more locks, held while its folder is watched and after its index
  couldn't be built.
- Each process looks once a second for a vault's missing folder, and for an index file
  that was deleted, and then opens the vault again (`reopen_vaults`).
- Each process that finds the embeddings endpoint down holds a lock too, and asks it again
  every 30 seconds, so all of them report the same.

### Ranking in a large vault

FTS5 scores every note that has any word of a query, so the time grows with the
vault: a sentence takes about 35 ms in 22,000 notes and 200 ms in 100,000. From
2,000 notes on, a vault also has a [Tantivy](https://github.com/quickwit-oss/tantivy)
index (`index/word_index.py`), which passes over notes that can't reach the first
places: 3 and 4 ms for the same.

- **The answer is the one FTS5 gives**, with the same scores and order. Tantivy only
  proposes notes. Each is scored again with FTS5's formula, from word counts made by
  FTS5's own tokenizer, until none that is left can still come before those found.
  Tantivy's scores must not be too low for that. Its average length counts replaced
  and deleted notes for a while, so a search reads the average it uses and allows for
  the difference. A short note with a long title counts as longer than it is; such
  notes are searched for on their own. (A search during which an update ends can see a note as it is a
  moment later.)
- **It lives in `<index file>-words/<id>/`.** The table `word_index` says which folder
  is in use, and how often it was written.
- **A saved note is found at once.** Triggers put each changed note in `word_changes`,
  in the transaction of the change, and a search reads up to 50 such notes itself. With
  more of them waiting, FTS5 answers.
- **One thread for all vaults** (`index/word_worker.py`) brings the folders up to date,
  500 notes at a time, shortly after a change. When several server processes share an
  index, Tantivy's lock on the folder lets one at it. It commits to the folder first and
  then to SQLite, so a process that stops in between leaves notes that are only taken
  over once more.
- **A phrase or an id** (`"red door"`, `ABC-123`) needs the order of the words, which
  only FTS5 has. It scores the notes that have it, if they are few (up to 300, fewer for a
  long query), and those are ranked with
  the ones Tantivy proposes. So are words of more than 32 letters. With `match_all`
  FTS5 does the whole search, and so it does when more notes have the phrase.
- **Anything else is left to FTS5**: a search for more than 200 notes, one whose filters
  keep few of the first 5,000, one where so many notes come close that FTS5 is as fast.
  So is every search for a minute after an error in the folder, which is then made
  again, whether a search or an update ran into it.
- **Recall and the check for similar notes** rank the same way. How many notes have each
  word of a prompt comes from Tantivy too.
- **A misspelt word**: a list of all different words, in a second small Tantivy index
  in the folder's `known/`, gives those that are near. A word stays there when no note
  has it any more; the number of notes that have it, now 0, then leaves it out.
  Without a word index, the words of a small vault (20,000 at most) are kept in memory
  until a note changes (`index/spelling.py`).
- **Snippets, marked words and "has every word"** are about a few notes that are already
  found, but FTS5 goes through all that have the words. From 10,000 notes on
  they are asked of a copy in memory of just those notes (`index/few_notes.py`),
  unless those are very long.

In 100,000 notes, recall for a prompt of 12 words takes 7 ms instead of 240, and for one
of 100 words 10 ms instead of 670. A misspelt word takes 4 ms instead of 350.

### PostgreSQL

1.0 keeps accounts, settings and history in PostgreSQL, so that several server
processes can share them. It replaces SQLite for these; there is no choice between
the two, as each query would have to be written and tested twice.

The **index stays an SQLite file**, which the processes share. Measured with the same
notes and saves going on, it answered 3 to 4 times as many searches a second as our own
ranking in PostgreSQL. Of the extensions, `pg_search` was no faster on real text;
`pg_textsearch` was, but it can't find a word by its beginning, needs
PostgreSQL 17, and would have to be installed on a company's own server.

- **Connections** (`database/pool.py`): psycopg 3 with its pool, at most 10 for
  each process, checked before use, so a restart of the database fails no
  later request. `with pool.connection()` is one transaction. The session's
  time zone is UTC. PostgreSQL 16 or newer, in UTF-8; anything else stops
  the start, with the reason and without the password. An address in which
  part of the password would be read as the host, port or name is refused
  before anything can log it.
- **Changes to the tables** (`database/migrate.py`): numbered SQL files, each run
  once and listed in `schema_migrations`. All that are due run in one
  transaction under an advisory lock, so a failure changes nothing and
  processes that start together don't run them twice. A database that a
  newer release has changed is refused.
- **psycopg** is under the LGPL, used as a library and unchanged, which
  Cerebrum's MIT license allows.

## 5. API surface

All endpoints under `/api`.

Every vault-scoped route (notes, graph, backlinks, search, tasks,
attachments, vault settings) is served twice: under `/api/v/{vault}/`, the
only copy in the OpenAPI schema, and bare, as the paths below, which serve
the main vault. Only the `/v/{vault}` path picks a vault: a bare path
always means the main vault, and a `?vault=` on it is ignored, so each
vault has one address. The routes that list (notes, note problems, backlinks,
graph, search, tasks, activity) answer 422 to any other query parameter they
don't take (`refuse_unknown_query`), rather than ignore it. Notes, backlinks,
tasks, done tasks and a tags-only search answer a page at a time when asked:
`limit` (1 to 500) and `cursor`, with the next cursor in the `X-Next-Cursor`
header, which CORS exposes and the last page leaves out. The cursors are the
keysets of the MCP tools below; a task's is its path and line, a done one's
its date, path and line. One that is malformed or for
another kind of list (notes, open tasks, done tasks) answers 422. An edit that
moves a note's lines between two pages can make one skip or repeat a task of
that note. Without
`limit` a list comes whole, because the web app and the offline copy read
whole lists. Every
request goes through the same access check (`api/deps.py`'s `get_vault_access`, a dependency of the whole vault-scoped
router, asking `vaults.py`'s `access_vault`, which asks `vault_role`; MCP's
`resolve_vault` asks the same function). An unknown vault and one the
caller may not use both answer 404, so a caller learns no names of vaults
it can't use. Writes to a vault the caller may only read answer 403, and
writes to an extra vault that isn't `ok` 503; the main vault's write
recreates its missing folder.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness, unauthenticated: `ok`, or `degraded` when any served vault isn't `ok` (its folder is missing or not a folder, or it failed to start) -- with a 503 only when it is the main vault, so a missing extra vault doesn't keep the frontend container or the desktop app from starting. Same keys either way; it never names the vault; the startup log does |
| GET | `/api/vaults` | The vaults the caller may use, main vault first: `{ name, is_default, read_only, role, link_format, ok, status, source, unavailable_reason }` each, where `role` is the caller's `vault_role` (`read`, `propose`, `write`, `maintainer` or `owner`; an admin acts as `owner`), capped at `read` for a read-only token or vault, `read_only` true below `write`, and `ok` is false when the folder is missing or not a folder, or the vault failed to start. `status` is `ready`, `indexing` (a vault created in the app that is building its first index; `ok` stays true and writes are accepted) or `unavailable` (`ok` false); `source` is `env` (the main vault and `CEREBRUM_VAULTS`) or `runtime` (created in the app); `unavailable_reason` is set for an admin caller only, as it names server paths. Vaults the caller may not use are left out |
| POST | `/api/vaults` | Admin only. Body `{ name }`: create the runtime vault `<CEREBRUM_VAULTS_DIR>/<name>`, adopting an existing folder. 201 with `{ vault: VaultInfo, adopted }`, listed as `indexing`. 409 for a blank base folder, a taken name (a removed vault's name too, with a hint to restore it) or a folder that fails the checks; 400 for an invalid name |
| GET | `/api/vaults/removed` | Admin only. The removed runtime vaults, each `{ name, removed_at }` |
| DELETE | `/api/vaults/{name}` | Admin only, runtime vaults only. Ends access, keeps the folder, the vault's rules and the name. 204; 404 for an unknown name; 400 for the main vault or an env vault |
| POST | `/api/vaults/{name}/restore` | Admin only. Restores a removed vault with its folder (created empty if gone) and its rules. 200 with `{ vault, adopted }`; 404 for an unknown name; 409 for a vault that isn't removed or a folder that fails the checks |
| GET | `/api/notes` | List notes (path, title, tags, created, updated) from the index, by path; narrowed by `folder` and `changed_since` as `list-notes` is |
| GET | `/api/properties` | `[{ key, notes }]`: the frontmatter keys in use and how many notes have each, the most used first (`limit`, 1 to 500, default 100) |
| GET | `/api/note-problems` | List the notes that need repair, with what is wrong (`limit`, 1 to 500, default 100) |
| GET | `/api/notes/{path:path}` | Fetch one note: raw markdown + parsed metadata + `version` (sha256 of the file's bytes on disk) |
| PUT | `/api/notes/{path:path}` | Create or update a note (body = raw markdown). Optional conditions, checked under the same per-file lock as the write: `X-Base-Version: <version>` refuses with 412 if the file changed or was deleted since that version was loaded; `X-Create-Only: 1` refuses with 412 if a note already exists. Custom headers rather than `If-Match`/`If-None-Match`, which nginx's not-modified filter evaluates itself. Without them, the save is unconditional as before |
| DELETE | `/api/notes/{path:path}` | Delete a note: move it and its attachments to the [trash](#trash), or delete them for good when the retention is 0. 204; 400 for a note already in the trash |
| GET | `/api/trash` | `{ total, notes: [{ path, original_path, deleted_at }], retention_days }`, the last deleted first; `limit` (100, at most 500). 403 without write access |
| POST | `/api/trash/restore` | `{ path }` (in the trash) → `{ path }` (restored). 409 when a note is at the original path now, 404 when it is no longer in the trash, 400 for any other path |
| GET | `/api/notes/{path:path}/version` | `{ version }`: the same without the text, for an open note to see whether its file changed. Not in the read log |
| GET | `/api/notes/{path:path}/history` | `{ versions: [{ id, path, at, user_id, username, channel, action, deleted, moved_from, moved_to }], next_cursor }`, the newest first; `limit` (50, at most 200) and `cursor`. `path` is where the note was then. Works for a note that is gone; empty for a path the [history](#history) never saw. 403 without write access, 404 when the vault keeps no history |
| GET | `/api/notes/{path:path}/history/{id}` | `{ id, path, content }`: the text of one version, at the version's own `path`. 404 when the history doesn't have it (any more) |
| POST | `/api/notes/{path:path}/history/restore` | `{ id, path?, base_version }` → the note. Saves that version's text (from `path`, when the note was elsewhere then) as a new version of the note. `base_version` is required: the note's `version` now, or null when there is none; 412 otherwise |
| GET | `/api/changes?after=...` | `{ changes: [{ path, at, channel, action, deleted, moved_from, moved_to, user_id, username }], cursor, more }`: what the [history](#history) recorded after `cursor`, note by note, the oldest first; `limit` (200, at most 1,000). Without `after`, a cursor and no changes. 410 for a cursor from before what is kept, or below write access for the cursor of an empty history once it has changes, so that a reader learns no names of notes deleted before; 404 when the vault keeps no history. Open to every reader, as it gives no text; `user_id` and `username` are null below write access |
| GET | `/api/deleted-notes` | `{ total, notes: [{ path, deleted_at, username, version }] }`: the deleted notes that are in the [history](#history) and not in the trash, the last deleted first; `limit` (100, at most 500). `version` is the last one with a text. 403 and 404 as above |
| DELETE | `/api/trash/{path:path}` | Delete one trashed note for good. 204 |
| POST | `/api/notes/{path:path}/move` | Relocate a note and/or rename its title (`{"new_path": "...", "title": "..."}` body, `title` optional) and rewrite every note's links that pointed at it (markdown links always, wikilinks only where they would stop resolving to it -- see [Wikilinks](#wikilinks); a move into `.trash/`, the only hidden folder it accepts, leaves both kinds as written, so they work again once the note is restored); `new_path` may equal the current path for a title-only rename; 404 if source missing, 409 if destination exists |
| GET | `/api/graph` | `{ nodes: [{path, title, exists}], edges: [{source, target}], truncated }`. With `path`, and optionally `depth` (1 to 3), the notes around that one, at most 200 with 1,000 links; `truncated` then says what was left out (null otherwise), and an unknown path answers 404 |
| GET | `/api/notes/{path:path}/backlinks` | Notes that link to this note |
| GET | `/api/search?q=...` | Full-text search over title, frontmatter `description` and body via `notes_fts`; each word in `q` is a prefix term and a note matches when it has any of them. Words in quotes are one phrase instead; an id-shaped token (`ABC-123`, `!245`, `v0.8.0`) is also matched as a phrase that counts ten times, beside its parts (at most 64 characters, and 20 of them), so the notes that hold it rank above those with a part of it. With search by meaning, a query with quoted words finds only what keyword search finds. In a query of at most two words outside quotes, and for words of letters and digits (`q3`) in any query (not the parts of an id), the word itself is a second term beside its prefix, so that `cat` ranks above `category`. Ranked by `bm25` with title+description weighted 5:1 over the body, ties broken by `updated`, then file mtime, then path. Each hit is a note's metadata plus its `description` (null when it has none); REST returns at most the best 200 for a query with words, or every match for one of tags alone. A query with words also gives `score` (higher is better: the negated `bm25`, a fused-rank score in the fused part of a hybrid answer, the cosine similarity in `meaning` mode; comparable only within one answer and one `match`), `match` (`all`, `some`, `meaning`) and `snippet`. `mode` (`keyword`, `hybrid`, `meaning`) overrides the instance's for one call; `X-Search-Mode` names the one used and `X-Search-Meaning-Skipped` why meaning was not. A word on a vowel and `y`, with or without `s`, `ed` or `ing`, is also looked up with the `y` kept, as the stemmer has "deployment" apart from "deploy". A query with at most five words, none quoted, that finds nothing is tried again with each word replaced by the nearest one in the index (one letter wrong, two from eight letters on); the hits are then for the query in `X-Search-Corrected`. `folder` and `changed_since` narrow it as for `/api/notes`, `limit` and `offset` page through it. `#tag` keeps notes carrying that tag or one nested under it (`#work` matches `work/clientA`, not `workshop`), `-#tag` drops them, `#"two words"` quotes a tag with a space; tags ignore case and must all match. A `#` only starts a tag at the start of `q` or after a space, and a tag needs more than digits (`issue #42` stays words, as in Obsidian). `status:open`, `due<2027-01-15` (also `<=`, `>`, `>=`) and `-status:open` filter by [frontmatter](#properties), `status:*` by having any value; only where a note has the key, else the token stays words. With filters but no words, every note they keep is listed by path. A note whose frontmatter has `superseded_by` ranks after all others in a search for words (one of only filters stays in path order), and its hit carries that value, as written (several joined by commas, cut after 200 characters); `/api/recall` leaves it out. Empty/whitespace `q` returns `[]` |
| GET | `/api/search-vaults?vault=...&vault=...&q=...` | The same search over several vaults, the one route that reads more than one. It is outside the vault-scoped routes and checks the access to each vault itself. `hits` holds the best hit of each vault in the order they are named, then the second best of each, and so on, since scores of different vaults do not compare; each hit names its `vault`. `vaults` says for each the `mode` used and why meaning was skipped. `mode`, `folder` and `changed_since` as above; `limit` is for the whole answer (50, at most 200) and there is no paging. 404 for the whole call when a vault is missing or not readable by the caller, else 503 when one is unavailable or still building its first index: an answer never leaves a vault out silently. No MCP tool offers it. |
| POST | `/api/recall` | The notes that answer a whole prompt, for a hook that adds them to what an assistant reads: `prompt`, `k` (5, at most 20) and `vaults` (the main vault; several take turns and are refused as in `/api/search-vaults`) in, `notes` out, each with its `vault`, `score`, `match` and `snippet`, often none. Keywords only (`search/recall.py`): words and ids in over a quarter of the notes are dropped, but never one in three notes or fewer; words of any talk with an assistant, English and Italian (`search/plain_words.py`), rank the notes but don't mean one; of the weight of the rest, where a word weighs more the fewer notes have it, a note must hold a fifth, with two words or one in its title or description, or two fifths with one rare word in its text; a rare word in its title, a rare one written as a name (a capital letter inside a sentence), its whole title in the prompt (two words or more, or a prompt of at most three), three words in its title and description, plain ones too, with one of four letters or more in the title, or any word that is not plain of a prompt of at most three are enough by themselves; notes that score under 0.4 of the best of these are left out; one that `/api/reviews` would list has the day it was due in `review_due`; a note with an id that has letters (`ABC-123`), or with a `#245` that few notes have, stays, while `1.5` is a word like others. No limit is an absolute score, which would depend on the vault. The prompt is plain text: `#` and quotes mean nothing. A read by `POST`, so that prompts stay out of URLs and logs, and open to read-only tokens. Not an MCP tool: an assistant that searches writes keywords. |
| PATCH | `/api/notes/{path}/properties` | `{ set: { key: value }, base_version }` → the note: sets frontmatter keys (text, number, true/false; a plain day is saved as a date; null takes the key out) and leaves the rest of the file as it is; a block where the key can't be changed alone (given twice, or sharing its value through an anchor) is written anew, the text after it still untouched. A key is matched whatever its capitals. 412 when the note is no longer at `base_version`, 422 for `created`, `updated` or a list. Needs write access |
| GET | `/api/board` | `{ path, title, query, group_by, columns: [{ value, total, cards }], card_properties, card_tags, you, boards }`, for the board of the note `path` or the default one; at most `limit` cards a column (100, at most 500). 422 when the note has no `type: board` or a bad value |
| GET | `/api/reviews` | `{ today, period_days, due, stale }`, each list `{ total, notes: [{ path, title, day }] }` with at most `limit` notes (100, at most 500). **Due**: `review_by` is today or before and there is no `reviewed` on or after it, or `reviewed` is `period_days` ago. **Stale**: neither key, and `updated` (or the file's date) at least `period_days` ago; daily notes and templates are left out. Notes with `superseded_by` are in neither. "Today" is in the vault's time zone |
| GET | `/api/proposals` | `{ total, proposals }`, the newest first (`state` `open` or `decided`, `path`, `limit`): everyone's for a caller who may write, otherwise its own. See [Proposals](#proposals) |
| GET | `/api/proposals/{id}` | One, with `text`, `base_text` and `base_version` (what it was made from) and `current_text` and `current_version`; 404 for who may neither write nor proposed it |
| PUT | `/api/proposals/{id}` | `{ revision, version, text }`: its author changes it, having compared `text` with the note at `version`. 409 when decided or at another revision, 412 when the note is not at `version` |
| POST | `/api/proposals/{id}/withdraw` | Its author takes it back |
| POST | `/api/proposals/{id}/accept` | `{ revision, version, text? }`: save it, or `text`, or delete the note. Write access. 409 when the proposal is not at `revision`, 412 when the note is not at `version` |
| POST | `/api/proposals/{id}/reject` | `{ revision, reason }`. Write access |
| GET | `/api/tasks` | Every open (unchecked) markdown checkbox across the vault, with its note's title and tags, ordered by note path then line. Each item: `path`, `title`, `tags`, `line` (file line), `text` (without the done marker), `done`, `done_date`. Notes under the templates folder are left out |
| GET | `/api/tasks/done?since=YYYY-MM-DD` | Ticked tasks whose done marker is dated `since` or later, newest date first, then by path and line; same item shape. A task ticked without a marker isn't listed. Templates are left out |
| POST | `/api/tasks` | `{ text, date, heading? }` → 201 `{ note, task }`: appends `- [ ] <text>` to the daily note for `date` (the client's today), creating it with `# <heading>` (the vault's `daily_heading`, or an English long date, when omitted) if missing. The rest of the file is left byte for byte. Text is put on one line; empty text is 422, and a note ending inside an open code block is 409 |
| POST | `/api/tasks/done` | `{ path, line, text, done, date? }` → `{ note, task, changed }`: ticks the task on that file line with `✅ <date>` (`date` required to tick) or unticks it, removing the marker. Only that line changes; frontmatter and `updated` are left alone. 409 if the line no longer holds a task with that text (the task is never searched for elsewhere), 404 if the note is gone; either way nothing is written and the note's index rows are refreshed. A task already in the asked-for state is left as it is, with `changed` false and no activity recorded |
| POST | `/api/folders/move` | `{ folder, new_folder, into_existing }` → `{ folder, moved, failed }`: moves a folder's notes one after another, each as `POST /notes/{path}/move` does, then its other files. 409 when anything is at the new path, or with `into_existing` when a note is where one of these would go, 404 when no note is in the folder. `failed` names the notes that stayed. The watcher leaves out moves made here (`index/own_moves.py`), which are relinked already; when the process that makes one dies on the way, a later rescan rewrites the links that are left. One activity entry, `folder-move` |
| POST | `/api/tags/rename` | `{ tag, new_tag }` → `{ tag, changed, failed }`: renames a tag and those under it in the front matter of every note the index lists with it. Only the changed entries are written anew; a tag that is there twice then is kept once. Like a relink no save: `updated` changes where a note has one. `failed` names the notes that could not be changed; 404 when no note has the tag. One activity entry, `tag-rename` |
| GET | `/api/vault-settings` | `{ daily_note_folder, templates_folder, link_format, home_note, daily_heading, read_only }` -- the effective vault conventions (environment, then stored in the app, then inherited or default; see [Settings in the app](#settings-in-the-app)); the web app loads it on start and on login and keeps the last copy for offline use |
| POST | `/api/attachments?note_path=...` | Upload an image or a document (raw bytes) into the note's `<stem>.attachments/` folder |
| GET | `/api/attachments/{path:path}` | Serve a file inside a `*.attachments/` folder, or an image (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`) anywhere in the vault; neither from a hidden folder. Checked after symlinks are resolved, so nothing under `.cerebrum/` (the index, the accounts file of 0.10) or any other hidden folder, and no non-image file outside `*.attachments/`, is ever served |
| GET | `/api/attachments/find?name=...&from=...` | Where the image an embed like `![[cat.png]]` in note `from` refers to is: `{ path }`, chosen like a wikilink among same-named images; 404 if none |

Sign-in routes live outside the authenticated API (no bearer token needed unless noted):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/auth/methods` | `{ password_login, oidc: { provider_name } \| null }` -- which sign-in options the login and register pages show; never the issuer or client id |
| POST | `/api/auth/oidc/start` | `{ intent: "login" \| "register" \| "link", username?, invite_token?, current_password? }` → `{ authorization_url }`, and sets a ten-minute flow cookie. `register` checks the invite and the username first (400 / 409). `link` needs a browser-session access token (a personal API token gets 403) and, for an account with a password, the current password (403 if wrong, counted toward the wait for wrong ones). 404 with no provider configured |
| GET | `/api/auth/oidc/callback` | Where the provider sends the browser back. Success redirects to `/?oidc=1` (sign-in and invite sign-up, with the refresh cookie set) or `/settings` (link); a failure redirects to `/login`, `/register` or `/settings` with `?oidc_error=<code>` |
| GET | `/api/status` | How the server is doing, for an admin: `{ version, commit, status, started_at, embeddings, vaults }`, and per vault its `status` and `reason`, `notes`, `note_problems`, `watching`, `meaning` (`{ embedded, failed }`) and `history`. Read from each index as a request would. `/metrics` (`CEREBRUM_METRICS`, off by default) gives its counts and states to Prometheus, on the backend only: no sign-in, and nginx doesn't forward it. |
| GET | `/api/openapi.json` | The OpenAPI description, for a signed-in caller. The backend's own `/openapi.json` is open, but nginx doesn't pass it on |
| GET | `/api/version` | `{ version, commit }` of the running server, for a signed-in caller (authenticated): the release version (`cerebrum.__version__`, bumped by the release tool and also told to MCP clients) and the commit its image was built from, null for other builds. Left off the open `/api/health` |
| GET | `/api/account/identity` | `{ linked, provider_name, display_name, has_password, password_usable }` for the caller (authenticated) |
| DELETE | `/api/account/identity` | Unlink the caller's provider identity; 409 when their password can't sign them in, since unlinking would lock them out |

In a read-only vault (`CEREBRUM_VAULT_READ_ONLY`, or `read_only` for an extra vault) the vault-writing routes -- `PUT` and `DELETE /api/notes/{path}`, `POST /api/notes/{path}/move`, `POST /api/attachments`, `POST /api/tasks`, `POST /api/tasks/done`, `PATCH /api/notes/{path}/properties`, `POST /api/trash/restore` and `DELETE /api/trash/{path}` -- answer 403 "This vault is read-only" (the upload before its body is read). Account, token and admin routes keep working: they write the accounts database, not the vault.

A read-only API token (see [Access](#access)) is refused with 403 at four layers, so no route added later can miss it: the whole authenticated router refuses it on any method but `GET`/`HEAD` (`refuse_read_only_writes`), `require_admin` refuses it on every admin route whatever the method, and the owner token routes and the whole `/api/account` router depend on `require_full_caller`, so even `GET /api/tokens` and `GET /api/account/identity` are refused. What is left is `GET /api/vaults` and a vault's `GET` routes, where `access_vault` caps its role at `read`. A token for certain vaults (`api_tokens.vaults`, a list of `vaults.id`) is refused like it by `require_admin`, `require_full_caller` and `refuse_non_person` (`Caller.notes_only`), and `caller_role` gives it no role in any other vault. A token past `expires_at` gets 401 with the reason, and one with an `expires_at` may read but not change tokens, accounts, access, vaults or settings (`refuse_expiring`, which `require_admin` and `refuse_non_person` ask). Both limits are read from the token's row on every request. `POST /api/tokens` and `POST /api/accounts/{id}/tokens` take `expires_in_days` and `vaults` (names; 404 for one the caller can't use), `POST /api/accounts/agents` takes `expires_in_days`; with `token_max_days` set, a longer or missing `expires_in_days` is 422.

The admin routes that manage access (`/api/vault-rules`, `POST /api/accounts/agents`, `/api/accounts/{account_id}/tokens`, `GET` and `PUT /api/instance-settings`, `GET /api/activity`, `GET /api/activity.csv`) and a vault's `GET`/`PUT /api/vaults/{vault}/preferences` are listed in the docs' generated REST API reference. The rules API names every vault by its current name, the main vault included, and translates the main vault's to and from the stored `@main`.

The MCP server at `/api/mcp/` exposes the same vaults as tools, authenticated with a personal API token. A read-only token's `token_id` and `read_only` travel in the MCP access token's claims; the tool list is the same for every caller, and each write tool refuses a read-only token per call, after the access check, so the refusal never confirms a vault the account can't use. Every vault-scoped tool takes an optional `vault` (a name); without it the tool uses the main vault. Each call resolves the vault through `vault_role`, as REST does: an unknown vault and one the caller may not use fail with the same message, and a write to a vault the caller may only read fails without writing. With more than one vault, or with `CEREBRUM_VAULTS_DIR` set (tools are registered for the vaults that can exist, not the current ones), a `list-vaults` tool returns what `GET /api/vaults` returns (with each vault's live `link_format`), and the `vault` argument and the unknown-vault error point to it; otherwise it isn't registered, so a single-vault server's tool list is unchanged, the argument and the error say to leave `vault` out, and the note-writing tools name the vault's live link format themselves, put in each time the tools are listed. While a vault is `indexing`, the tools that depend on its index (search, listing, graph, backlinks, tasks) wait up to 2 seconds for it, at most 8 calls at once in a process, and then fail with an error asking the caller to retry; reading a note by path and the write tools work. It keeps no sessions: a request needs no `Mcp-Session-Id` and one that is sent is ignored, so clients go on after a restart, a `GET` is answered 405, and each request gets one JSON answer rather than an event stream. A plain `tools/call` of protocol versions up to 2025-11-25 is answered by `mcp/direct.py`, behind the same authentication and with the same checks and answer, without the library's machinery for sessions.

| Tool | Purpose |
|---|---|
| `list-notes` | Notes' metadata from the index, by path, as `notes`, `total` and, unless it is the last page, `next_cursor`; a note has no empty fields, and no `title` that only repeats the file's name: `limit` (default 100, at most 500), `cursor`, `folder` (subfolders included), `changed_since` (file date, at or after) |
| `get-note` | The note's raw markdown as stored (frontmatter included), as plain text, then `version: <version>` in a second text block (or, when the note is cut at `max_chars`, that it was, and no version) and, for a note that needs repair (section 4), what is wrong in a third. With `section`, a heading or `Above > Heading`, only the text from there to the next heading of its level, without a version (`notes/sections.py`) |
| `search-notes` | Full-text search, same matching as `/api/search` (keyword-only when `CEREBRUM_MCP_SEARCH_BY_MEANING` is `false` and the call gives no `mode`), `#tag` and `key:value` filters included, cut to 10 hits after the tag filter. Each hit is `path`, `title` unless it only repeats the file's name, `score`, `match` and, when set, `tags`, `updated` (a date), `description` and `superseded_by`; a note of over 4,000 characters among the first five also has the `section` where the rarest words of the query are. After the fifth hit of a search with words, only `path`, `title` and `superseded_by`. Any hit that `/api/reviews` would list, as due or stale, has `review_due`, the day it was due. Optional `mode` and `folder`; when meaning was wanted and skipped, a second text block says why |
| `get-graph` | The link graph, including unresolved links: the notes within `depth` (1 to 3) links of `path`, or the whole vault; at most 200 nodes and 1,000 links, the closest or the most linked nodes, with `truncated` saying what was left out |
| `get-backlinks` | Notes that link to a note, paged like `list-notes` |
| `create-note` | Create a note; fails if one exists at the path. The answer has a second line when another note shares 70% of the words of both (`search/similar.py`): the new note is saved all the same. Notes of under 8 words, those with a date in their path and those in the templates folder are not compared, and in text without spaces between the words (Chinese, Japanese) most copies are missed |
| `update-note` | Replace a whole existing note, if it is still the version in the required `base_version`; `*` replaces whatever is there |
| `append-to-note` | Add markdown at the end of an existing note, keeping the rest |
| `edit-note` | Replace one passage (`old_text` must match exactly once, frontmatter included) |
| `delete-note` | Delete a note and its attachments folder, only if still at `base_version` when given; links to it stay, as unresolved links. They go to the [trash](#trash), and the answer names the path there, from which `move-note` restores the note |
| `move-note` | Rename or move a note to `new_path`, link-aware like the REST move, without the title change; answers with the new path and how many other notes were relinked |
| `list-tasks` | Open tasks, or (`status: "done"`) tasks ticked in the last `days` days (default 14); filtered by `tags` (`-tag` excludes, nested tags match), `folder` (subfolders included) and `text` (all words), cut to `limit` (at most 500), with the `total` before the cut. Each task carries its `path`, `line`, `text` and `done_date` |
| `add-task` | Append a task to the daily note for `date` (optional), creating the note if missing, with the heading of `daily_heading` or `# Monday, 26 October 2026` |
| `set-task-done` | Tick (`done: true`, done marker for `date`) or untick the task at `path` + `line` whose text is `text`, as `list-tasks` returned them; fails without writing if the line changed. `changed` is false, and no activity recorded, when the task was so already: of several callers ticking it, one gets true |

The task tools take an optional strict `date` (`YYYY-MM-DD`). Without it they use today in the effective time zone (`CEREBRUM_TIMEZONE`, else the one stored in the app, validated with `zoneinfo`; neither means the server's zone, UTC in the Docker image), and results echo the `date_used`. The web app never relies on this: it sends the device's local date.

Every list is bounded, so that no answer fills an agent's context. A limit above the maximum is refused, not clamped. A cursor is opaque and names the last row given (a keyset on `path`), not a count, so notes added or deleted between two calls never make a page skip or repeat one, and a cursor whose note is gone still works. `changed_since` compares the file's modification time, always includes a note whose last indexing failed, and is not a way to follow changes: dates don't reach the index in order, and deletions don't show, so the answer carries no watermark. As a backstop, a middleware on every server refuses a read tool's answer above 200,000 characters of text and names the arguments that narrow it; a write's answer is never refused, since the write was made.

When every vault is read-only, only the read tools (`list-notes`, `get-note`, `search-notes`, `get-graph`, `get-backlinks`, `list-tasks`, and `list-vaults` with several vaults) are registered, so `tools/list` shows exactly those. With at least one writable vault the write tools are registered and refused per call for a read-only one. A client holding a tool list from before the switch gets "Unknown tool" for the others. On a server with one vault the listed tools have no `vault` argument, though a call may still give it. A client that connects to `/api/mcp/?tools=memory` is listed `search-notes`, `get-note`, `create-note`, `append-to-note` and `edit-note` only, with shorter descriptions (`mcp/tool_sets.py`), plus `list-vaults` and the proposal tools where it would have them; another value is refused. It saves tokens and limits nothing: a call of any other tool is answered as ever.

`create-note` and `update-note` answer `Saved '<path>' (version <version>)`, not the note; that version is the next `base_version`, so whole-note writes chain without a read. `append-to-note` and `edit-note` answer `Saved '<path>'` with no version: the rest of the note may hold a change the caller never read, and a version that covers it would let `update-note` erase it. The server also sends short `instructions` on connecting (search with a few distinctive keywords, read the best hit, retry with other words), and a test caps the size of the tool list.

`append-to-note` and `edit-note` read and write under the same per-file lock (`modify_note` in `notes/service.py`), so a concurrent write to the same note can't be lost between the read and the write; neither needs a version.

`update-note` gets the same guarantee from `base_version`, the version REST's `X-Base-Version` takes, checked under the file lock. It is required because an optional check is skipped by the callers that need it; `*` makes overwriting an explicit choice. A stale version is refused with nothing written, and the refusal names neither the current version nor `*`: with either, a caller could retry without reading and lose the other change anyway. `delete-note` takes it as an option. A note `get-note` can't read (bytes that aren't UTF-8) gives no version, so replacing it takes `*`.

`{path:path}` uses FastAPI's path converter since relative vault paths
contain `/`. Clients must URL-encode path segments appropriately — this is
an easy source of bugs and worth double-checking when writing frontend
API calls.

Every refusal is `{ detail, code }` (`api/errors.py`): `code` comes from the
exception a refusal was raised from, or its status, and does not change; the
sentence may. A note's body can be `MAX_ATTACHMENT_SIZE_BYTES` at most.

## 6. Graph data model

- Nodes = notes (from the `notes` table). Edges = rows in `links`.
- Backlinks for a note are just `links` rows where `target_path` equals
  that note's path — the same table drives both `/api/graph` and
  `/api/notes/{path}/backlinks`.
- A link to a nonexistent note is a valid edge to a "ghost" node
  (Obsidian-style unresolved reference), carrying `exists: false` on
  `GraphNode` so the frontend can render and behave differently for it
  (see [Features](#9-features-design-notes)).

## 7. Tech stack

### Backend — Python, conventions matched from `interview-blueprint`

- **uv** for dependency management, `src/`-layout (`backend/src/cerebrum/`)
- **ruff** (line-length 88, target py312, the oldest Python the backend runs on, rules `A,B,C4,E,F,I,N,SIM,UP,W`)
- **mypy --strict**
- **pylint**
- **pytest** (`testpaths=["tests"]`, `pythonpath=["src"]` — no install needed to test)
- **pre-commit**, hooks with `language: system` (shells out to `uv run ...`)
- **pydantic-settings** `BaseSettings` + `@lru_cache get_settings()`
- **hatchling** as the PEP 517 build backend
- New, not present in interview-blueprint: **FastAPI** + **uvicorn** (API
  layer), **python-frontmatter** (frontmatter parsing), **httpx2** (the
  embeddings client, and FastAPI's `TestClient` in tests), **tzdata** (so
  `CEREBRUM_TIMEZONE` validates without the image's system time zone files)

### Frontend — React + TypeScript

- **Vite + React + TypeScript**, **react-router-dom** v6
- **CodeMirror 6** (`@uiw/react-codemirror` + `@codemirror/lang-markdown`)
  for the markdown editor — purpose-built for markdown, the same editing
  engine Obsidian itself uses, lighter than Monaco and far more capable
  than a bare `<textarea>`. Its look (`components/Editor/editorTheme.ts`) is
  made of the page's own colour tokens, so it follows every theme, and tells
  the parts of a text apart by weight and slant more than by colour. Long
  lines wrap; a phone has no line numbers.
- **react-markdown + remark-gfm** for the rendered preview mode (Edit /
  Preview toggle on the note editor). Frontmatter is stripped client-side
  before rendering (`lib/noteContent.ts`); inter-note links are resolved
  relative to the current note's directory with a JS port of the
  backend's `resolve_link_target` (same file) and rendered as in-app
  `react-router-dom` links, not full page loads — external links open
  normally in a new tab. The `[[` link picker is described under
  [Features](#9-features-design-notes).
- **mermaid** renders fenced ` ```mermaid ` blocks in the preview as SVG
  diagrams. Loaded lazily together with **DOMPurify** on the first
  diagram, so notes without diagrams pay nothing. `securityLevel:
  "strict"` plus a second DOMPurify pass over the final SVG (SVG profile,
  so `htmlLabels: false`), because note content is not trusted: any
  account and any MCP client can write notes. Dynamic-import chunks are
  built under `assets/lazy/` and kept out of the service worker precache
  (cached on first use instead), except workbox-window, which the PWA
  registration needs on every start.
- **react-force-graph** (2D canvas variant) for graph visualization —
  wraps d3-force physics with canvas rendering, zoom/pan, and node-click
  handling out of the box. Canvas rendering scales to hundreds of nodes
  far better than an SVG-per-node approach, where every node/edge is a DOM
  element.
- **node-diff3** for the editor's three-way line merge when a save finds
  the note changed since it was loaded (`lib/mergeNote.ts`).
- **Biome** for lint + format — one fast tool/config, mirroring ruff's
  role on the backend rather than combining ESLint + Prettier.
- A thin `fetch`-based API client; no data-fetching library yet (see
  Known Gaps).

### Desktop — Tauri v2, Linux

- **Tauri v2** over Electron — a native webview instead of a bundled
  Chromium, fitting a client that ships and does little on its own.
- The window navigates its webview directly to a configured cerebrum
  server URL — no bundled copy of the frontend, no bundled backend, so
  the existing cookie-based login works completely unchanged and the
  app requires zero backend changes. A minimal native bootstrap screen
  (URL entry, health-check, retry) is the only thing actually bundled;
  it's Tauri app plumbing, not a second copy of the notes UI.
- First launch, with no stored URL and no build-time default, health-checks
  `http://localhost:7811` once before showing the form, behind a neutral
  "Looking for a Cerebrum server on this computer…" status. Only a server
  that answered is handed to the normal submit path (validated, stored,
  connected); a miss shows the empty form with no error and stores
  nothing, so remote-server users never see a localhost error. One
  candidate only, no network scanning; existing installs still on 8080
  get the form.
- Switching servers starts from a native menu item (**Cerebrum › Change
  server…**, `src-tauri/src/lib.rs`), because the server's own page has no
  access to the app. It navigates the window back to the bundled page with
  `?change-server=1`, which shows the address form pre-filled with the
  current server instead of reconnecting. The menu keeps the standard Edit
  items, so copy and paste shortcuts still work on macOS.
- The health-check (`GET /api/health`) goes through **Tauri's HTTP
  plugin** (`@tauri-apps/plugin-http`), not browser `fetch()` — the
  plugin's request runs from the Rust side and isn't subject to the
  webview's CORS policy, unlike a JS-side fetch to an arbitrary
  cross-origin server. This keeps the "zero backend-touch" property:
  the configured server's `CORS_ORIGINS` setting never needs to include
  the desktop app's origin.
- The configured server URL persists via **`tauri-plugin-store`**
  (idiomatic Tauri v2 mechanism for one small setting) and the
  capability file grants no `remote` origin access to that
  user-configured URL — it's arbitrary input, not a trusted origin, so
  it never gets native Tauri IPC access.
- Packaging: `.deb` and `.rpm` for Linux x86_64, one universal `.dmg`
  for macOS and an NSIS setup `.exe` for Windows x64, all built by the
  release workflow and attached to each GitHub Release. A smoke-test
  workflow installs and launches the Windows build against a stand-in
  server on every desktop pull request. No installer signing or
  notarization, no auto-update (personal-use scope). See
  [Features](#9-features-design-notes).

## 8. Deployment

- `backend/Dockerfile`: `ghcr.io/astral-sh/uv:python3.15-trixie-slim`
  base, `uv sync --frozen --no-dev`, runs `python -m cerebrum.serve`.
- `frontend/Dockerfile`: multi-stage — `node:22-alpine` builds the static
  bundle, `nginx:alpine` serves it and reverse-proxies `/api/` to the
  `backend` service on the compose network (`CEREBRUM_BACKEND_ADDRESS`).
  The backend can come back on another address, and its old one can go to
  another container, the embedder included, which would then receive API
  calls and their tokens. So nginx resolves the name again every 5 seconds
  (an upstream with `resolve`; a name in `/etc/hosts` is read once, at
  start). For those few seconds requests still go to the old address; that
  is accepted, since every container on the network is the operator's own.
  Compose's `restart: true` under `depends_on` is left out: it stops the
  frontend first and starts it last, so an interrupted or failed `up` would
  leave the whole app down after the backend has recovered.
- Root `docker-compose.yml` wires `backend` + `frontend` from the
  published images only (`linux/amd64` and `linux/arm64`); building from
  source adds `docker-compose.build.yml` (`make up`). The same file is
  each release's `compose.yaml` download, with the default version pinned
  to that release. The vault is **bind-mounted** from the host
  (`${CEREBRUM_VAULT_HOST_PATH:-./vault}:/data/vault`), not stored in an
  anonymous Docker volume, so notes persist on the host filesystem
  independent of the containers — consistent with "no vendor lock-in."
- Both published ports bind to `CEREBRUM_BIND_ADDRESS`, default
  `127.0.0.1`: a fresh install is reachable only from its own machine.
  Phone or LAN use is an explicit opt-in (`0.0.0.0` or one interface's
  address, plus `CEREBRUM_TLS_SAN`), because plain HTTP on every network
  would expose the login page and the MCP endpoint to any network a
  laptop joins.
- `deploy/install.sh` is the no-clone install, attached to every release
  with a build attestation: it refuses to run as root, checks Docker and
  the ports, writes `.env` (both secrets, owner-only) and the vault folder
  on a fresh install, pulls, starts and waits for the health check, then
  prints the first-account token once. Rerunning it is the update path:
  it replaces `compose.yaml` with its release's copy and never touches
  `.env` or the vault. Each install is a separate Compose project named
  after its folder (default `~/cerebrum-server`), so it never shares
  containers with another install or a source checkout. CI runs it on
  x86_64 and arm64 against images built from the commit.
- `frontend` also serves HTTPS (`CEREBRUM_HTTPS_PORT`, default `7812`),
  self-signed, generated on first start by `frontend/docker-entrypoint.sh`
  and persisted in a `cerebrum_tls_certs` volume. Required for offline
  mode (§9 Access) — a service worker only registers in a secure context,
  which plain HTTP satisfies only for `localhost`, not a LAN IP. Plain
  HTTP keeps serving unchanged alongside it; HTTPS is opt-in by using the
  `https://` URL. The session cookie follows it (§9 Access).
- nginx limits requests with `limit_req`: `/api/auth/` per address, the rest of
  `/api/` per `Authorization` header (`CEREBRUM_SIGN_IN_LIMIT`,
  `CEREBRUM_API_LIMIT`; 0 is off), answering 429. It sends `/api/` the scheme
  the browser used and, as `X-Real-IP`, its address: that in
  `X-Forwarded-For` when the peer (`X-Cerebrum-Peer`) is in
  `CEREBRUM_TRUSTED_PROXIES`.

### Environment variables

Every variable, its default, and whether a Docker install's `.env` can set
it, is in the [configuration reference](website/docs/reference/configuration.md). A backend test keeps that
table equal to the variables the code, the `.env.example` files, the Compose
file and the install script use, and keeps the Compose file's defaults equal
to the backend's.

## 9. Features: design notes

The decisions behind each feature, grouped by area. What each feature does
and how to use it is in the docs; whether a release has it is in
`CHANGELOG.md`. Items marked **Not built** are deliberate gaps, with the
reason.

### Note management

- view/read a note
- edit a note's content and save changes -- every save from the
      editor sends the `version` it loaded (`X-Base-Version`). When the
      note changed elsewhere since (another device, a tick from the task
      list, an MCP client, a file edited on disk), the editor merges the
      two versions line by line and saves the result, so changes to other
      lines, such as a task appended to a daily note, are kept. When both
      touched the same lines, a dialog shows the differences and offers **Reload** (open the note as
      it is now; the unsaved text stays on screen to copy) or **Keep
      mine** (save over it). The Today button creates a missing daily note
      with `X-Create-Only`, so it never overwrites one created elsewhere.
- unsaved text is kept in `localStorage` (`lib/drafts.ts`), with the text
      it was made from: every second while it changes, and when the page is
      hidden or the editor goes. Opening the note brings it back, unsaved, merged with what
      changed since. Saving, discarding and logging out remove it; a session
      that ends by itself doesn't, and each account has its own. Where nothing
      can be saved (offline), leaving the note asks nothing: the text waits.
- an open note asks for its version on coming back to the tab and every 30
      seconds in front, and says when it differs from the one on screen.
- create a new note (pick a title/path, start writing) -- both note
      creation and rename/move use a shared folder-picker modal
      (`FolderPickerModal`) instead of a raw text path field: it lists
      the vault's existing folders, lets you descend into one, add a new
      one inline (just a path segment, no separate persisted "folder"
      entity -- see [Storage model](#2-storage-model)), and enter the
      file name, composing the final vault-relative path.
- delete a note -- `DELETE /api/notes/{path}` already existed but
      had no UI. Adds a "Delete" action next to Copy path/Rename with an
      inline confirm step (no modal needed, unlike rename/create --
      there's nothing to navigate or type), then routes back to `/`.
      Other notes' links that pointed at the deleted note become broken
      links (ghost nodes) rather than being rewritten or removed --
      consistent with [Link resolution rule](#3-note-format), same as a
      manually-deleted file would behave.
- rename or move a note to a different path/folder, **link-aware**:
      `POST /api/notes/{path}/move` physically relocates the file,
      preserves `created`, re-bases the moved note's own outgoing
      relative links so they still resolve to the same targets (they're
      relative to its folder, which just changed), and repoints every
      other note's links that targeted the old path so they resolve to
      the new one instead -- link text and any `#fragment` are rewritten
      in place, everything else in the linking note is left untouched. A
      note with unreadable content is skipped (logged) rather than
      aborting the whole move. To find incoming links it reads the
      notes the index points it to (`index/relinking.py`): those with a
      markdown link to the old path, those with a wikilink naming the old
      or the new file, and, since the index is disposable and may be
      stale, every note that has no row, whose file date differs from the
      indexed one, or that was saved in the last two seconds. While the index is first built it reads every note.
      The note's file is still what decides each rewrite. The
      same rename UI (and the same `move` endpoint, via an optional
      `title` field) also updates the note's frontmatter `title` --
      moving a note's path alone never changed its title before, which
      was surprising; now both can change together in one action, and
      the new title is reflected immediately in the sidebar and the
      graph (both read `title` from the index, refreshed as part of the
      same move/rename request).
- see when a note was created/last updated, surfaced in the UI --
      `Note.created`/`.updated` (already returned by the API, previously
      unused by the frontend) rendered as a muted line below the path
      header, formatted with the browser's locale/timezone via
      `Intl.DateTimeFormat` (`lib/formatDate.ts`). Updates live after a
      save or a rename, since both return the new `updated` timestamp.
- see the note's own vault-relative path, not just its title -- two
      notes can share a title (e.g. two different `CAD.md` notes in
      different folders), and the path is what you actually need to
      write a link to it. Shown read-only above the editor, with a copy
      button. Not written into the note's own frontmatter -- the path
      is derived from the file's location on disk, not stored data, so
      persisting it there would drift if the file were ever moved (see
      [Note format](#3-note-format)).

### Organization & discovery

- browse all notes grouped in a collapsible folder tree mirroring
      their vault paths (folders sort before notes, alphabetical within
      each level; expand/collapse state is per-session, not persisted)
- search notes by content (full-text, backed by the already-scaffolded
      `notes_fts` table — see [Index/cache architecture](#4-indexcache-architecture)).
      `notes_fts` was already kept in sync on every upsert/delete; this
      only needed `GET /api/search` (`index/db.py::search_notes`) plus a
      search box in the sidebar. Debounced (250ms) as-you-type, replacing
      the folder tree with a flat, relevance-ranked result list while a
      query has words; clearing the box restores the tree.
- filter notes by tag, in the sidebar search box. Typing `#` (or `-#`
      to leave a tag out) opens a list of matching tags with their note
      counts; picking one, or finishing a known tag with a space, turns it
      into a removable chip. The query syntax is the one `GET /api/search`
      and MCP `search-notes` share (`index/search_query.py` and
      `frontend/src/lib/tagQuery.ts`, both run against
      `fixtures/tag-query.json`):
      - `#work` matches the tags `work`, `Work` and `work/clientA`, not
        `workshop`; several tags must all match; `-#tag` drops notes
        carrying it (or one nested under it);
      - tags alone filter the cached notes in the browser, keeping the
        folder tree and working offline; once there is a word, the whole
        query goes to the server and the result is the ranked flat list.
        The browser never splits words itself (JavaScript's `\w` is
        ASCII-only), so accented words reach the server unchanged;
      - the tag still being typed only drives the suggestions; it filters
        once finished. Once a tag is picked, suggestion counts show what
        picking another would leave, and tags that would leave nothing
        are not suggested.

      Replaces the first pass's wall of tag pills, which grew with the
      number of tags and pushed the filtered tree off-screen.
- browse by tag on the front page (`/`, `pages/HomePage.tsx`; at `/tags` too,
      reached from the sidebar's **Tags** link once a vault sets a start note:
      when `CEREBRUM_HOME_NOTE` / a vault's `home_note` preference names a note that exists,
      `/` redirects to it (`pages/StartPage.tsx`) and falls back to this page
      otherwise): every
      tag with its note count, nested tags on a line under their parent
      (a parent is listed even when only its children are used), and a
      field to filter the list. Tapping tags selects them and lists the
      matching notes, most recently updated first. The selection is the
      sidebar search box's chips (`TagSelectionContext`), so it follows
      the user into a note and back, but not across a reload. At phone
      width the first pick collapses the tag list to the chosen chips and
      a "Show all tags" toggle; wider, tags and results sit side by side.
      Leaving a tag out (`-#`) is done in the search box only. No per-tag
      pages or tag URLs.
- see backlinks for the current note
- traverse the link graph visually
- click a graph node to jump to that note
- see broken/unresolved links distinctly in the graph (ghost nodes,
      via `GraphNode.exists`)

### Cross-referencing

- see a rendered markdown preview with clickable links to other
      notes, not just raw text in the editor -- `[[wikilinks]]` included,
      with unresolved ones visibly marked and not clickable
- insert a link to another note while writing, via an
      autocomplete/picker triggered while typing. The trigger UX is
      Obsidian-flavored (`[[`, refined by whatever's typed after). It
      inserts a standard markdown link (`[title](path.md)`) by default,
      or `[[name]]` / `[[name|title]]` when the vault's
      link format (`CEREBRUM_LINK_FORMAT` or the stored preference) is `wikilink` (see
      [Product vision](#1-product-vision)); the name gets a folder only
      when another note shares it.
      Backed by the already-loaded `notes` list (title/path substring
      match), not the full-text search endpoint -- title/filename
      matching is the right mental model for "which note do I mean," not
      body-content search. `lib/noteContent.ts::relativeLinkPath` is the
      insertion-side inverse of `resolveLinkTarget`, computing the target
      path relative to the current note's own directory (mirrors the
      backend's `_relative_link_text`). Implemented as a CodeMirror
      `@codemirror/autocomplete` completion source
      (`Editor/noteLinkCompletion.ts`) so it only activates after `[[`,
      and its `apply` consumes an auto-closed trailing `]]` if present.

### Proposals

- <a id="proposals"></a>The create, edit or delete of an account with `propose`
  becomes a row in the accounts database (`proposals.py`), not a file: a draft in
  the vault would be indexed, watched, synced and backed up as a note. The row
  keeps the note it was made from, for the three-way merge the web app makes
  when the note changed since.
- Its author's revised text is made from the note they compared it with, so an
  overlap that they solved is solved.
- One open proposal per author and note. A further change raises `revision`, and
  whoever decides names the revision they read, so nobody accepts another text.
- Accepting is a normal save with the note's version as its condition, and the
  history names the author. The note is written first and the row marked after: a
  crash in between leaves a proposal that is found out of date, never one marked
  accepted that isn't in the vault.
- The routes and tools stay the same for every level and answer 202 (REST) or a
  sentence (MCP). The two MCP tools of their own are listed only to a caller with
  `propose` somewhere, as each listed tool costs every session context.
- **Not built:** proposing a move or an image, and telling anybody by mail.

### Access

- access their vault from any device via a browser (self-hosted,
      single server)
- register/log in/log out; sessions persist across browser restarts
      via a rotating, hashed, `httpOnly` refresh-token cookie, with a
      short-lived JWT access token held in memory. Reuse of a rotated
      refresh token revokes the whole token family (theft detection).
      Logging out (`POST /api/auth/refresh/logout`, under the cookie's path
      so the browser sends it) revokes the family, clears the cookie and,
      in the web app, deletes every vault's offline copy; it answers 204
      with or without a cookie. An access token already issued lives out
      its few minutes.
      An access token must carry an expiry, an issue time and this
      instance's audience: a random id each accounts database generates
      the first time it is opened (`instance` table). So a token another
      Cerebrum issued is refused even if the two share `AUTH_JWT_SECRET`
      (for example a read-only second instance set up from a copied
      `.env`), and a token without an expiry is never accepted. Tokens
      issued before this rule are refused once; the web app's refresh
      gets a new one, so nobody is signed out.
      Registration requires an invite token (first account bootstraps
      via `AUTH_SETUP_TOKEN`; every account after that needs an
      admin-generated invite).
- generate and manage personal API tokens (for MCP/programmatic
      access), each independently revocable, from Settings. A token can be
      marked read-only at creation (`api_tokens.read_only`): it reads notes
      wherever its account can and is refused every write, token, account
      and admin route (see [API surface](#5-api-surface)). Tokens that rely
      on a limit v0.6.0 doesn't know get a prefix in front of `cbm_pat_`
      -- `ro_` for read-only, `ag_` for a full token of an account that
      can't sign in, `li_` for one with an end date or for certain vaults -- and are stored as the hash of `scoped:` + the token,
      which v0.6.0's plain-hash lookup never matches. A downgrade therefore
      refuses them instead of widening them (v0.6.0 ignores rules). The
      prefix alone picks the hash form at verification.
- (admin) generate invite tokens and deactivate other accounts from
      Settings; deactivating a user immediately revokes their sessions
      and API tokens. Self-deactivation is rejected, and so is deactivating
      the last active admin who has a password (the break-glass sign-in
      when an OpenID Connect provider is down). An account can be reactivated,
      with no old session or token, and a deactivated one erased
      (`accounts/lifecycle.py`): the row stays under another name, as the
      activity log, note history and proposals hold its number, and
      `erased_accounts` keeps it from coming back. An admin can also make a
      link with a new password for someone else's account, once and for 24
      hours; its token is after the `#`, so no server log has it.
- serve a vault some other tool owns without writing to it
      (`CEREBRUM_VAULT_READ_ONLY=true`, see
      [Storage model](#2-storage-model)): everyone can read, search and
      graph it, and the web app hides its write controls behind a "This
      vault is read-only" banner.
- use several vaults behind one login (`CEREBRUM_VAULTS`, see
      [Storage model](#2-storage-model)). One function decides access,
      `accounts/vault_access.py`'s `vault_role(auth_db, user_id, vault)`,
      answering `write`, `read` or nothing; REST and MCP both ask it. In
      order: an admin gets `write` and rules on admins are ignored (setting
      one answers 409); the
      account's rule on the vault (`vault_rules(vault_id, user_id, role)`,
      role `read`, `write` or `none`) gives its role, `none` giving nothing;
      without a rule the higher of what the person's provider groups give and
      the vault's `access_without_rule` applies, which on
      the main vault is `CEREBRUM_MAIN_VAULT_ACCESS` when set (`write`,
      `read` or `none`), else the default stored in the app, else `write`,
      and on other vaults the stored default or nothing; a read-only vault caps the
      answer at `read`. Rules hang off a vault's identity, a row
      of `vaults(id, key, source, ...)`: the key is the vault's name, or the
      reserved `@main` (`rule_key`, which no vault name can be) for the main
      vault, so renaming it with `CEREBRUM_VAULT_NAME` keeps them. At startup
      `accounts/vault_identity.reconcile_vaults` gives every configured vault
      its row and keeps it while the vault is configured at each start (its
      folder may move). A vault the settings stopped listing keeps its row,
      marked `absent_since`; listed again with the same folder it gets its
      rules back, and with a different folder it is a new vault (the old row
      is retired, `removed_at`), so a reused name inherits no rule and no
      policy. A rule on a vault no longer served grants nothing until it is
      back. Per-vault policy (`access_without_rule`, `review_period_days`) is
      `vault_policy(vault_id, ...)`. Each account has a `kind`, `person` or
      `agent`, set when it is made, which says whether it can sign in; an
      agent is never given a password or a provider identity. `is_admin` and the rule are read fresh, in
      one locked read, on every call, so a demoted admin (including by
      `OIDC_ADMIN_GROUP`) or an account whose rule changed gets the new
      answer on its next request. A read-only token's cap is applied on
      top, by `vaults.caller_role`. With no rules and the default setting,
      every account sees exactly what it saw in v0.6.0. The web app shows a
      vault switcher only when the account sees more than one vault; the
      main vault keeps its addresses and the others live under
      `/v/<name>/`. An account without the main vault is sent from the bare
      address to its first listed vault, or to a "No vaults available"
      page, once a vault list arrives; offline sync deletes the main
      vault's copy only after a successful list that lacks it.
- Colour themes: six, chosen in Settings > Account > Appearance and kept per device in localStorage (`cerebrum-theme`, plus the last light and dark pick for the light/dark button at the foot of the sidebar). Each is a `:root[data-theme=<id>]` block in `index.css`; `lib/themes.ts` repeats its background, text and accent for the swatches and the phone status bar, and a test keeps them equal, and holds every theme to WCAG contrast (4.5:1 for text, 7:1 in the high-contrast ones, 3:1 for the outline of a field). `theme` in `ThemeContext` stays light or dark for the editor, diagrams and graph.
- Settings is up to six tabs kept in the URL hash: Account (password, sign-in provider, personal tokens), and, for admins, Access (accounts, vault access, agents), Preferences, Vaults and Server (instance settings, activity log). A vault owner who isn't an admin sees Access for their vaults, and a maintainer or owner sees Preferences for theirs. Whoever may write to a vault sees Trash, last, with the deleted notes of those vaults. Every panel stays mounted and inactive ones are hidden, but for the content of Trash, which loads when it is opened; the admin tabs appear once the accounts list loads, and a member never sees them or loads their data.
- <a id="settings-in-the-app"></a>Settings in the app. Some settings are editable in Settings with no restart: instance settings (`token_max_days` with 0 for no limit, `activity_log`, `activity_retention_days` with 0 meaning keep forever, `timezone` with `server` meaning the server's zone) on the Server tab, for admins, and a vault's preferences (`daily_note_folder`, `templates_folder`, `link_format`, `home_note`) on the Preferences tab, for admins and the vault's maintainers and owners (a person, never an agent or a token that is read-only, for certain vaults or has an end date). They are stored in `instance_settings` (one row) and `vault_preferences` (a row per vault identity) in the accounts database. `settings_store.py` resolves each field in order: a non-blank environment variable (the field is locked: a value in a PUT is a 409 naming the variable, `null` clears the stored value, which is kept as `shadowed`); the stored value; for a vault other than the main vault, the main vault's *environment* value (never its stored one; `home_note` is never inherited); the built-in default. A key in a `CEREBRUM_VAULTS` entry locks that field for that vault only. Blank variables count as unset. `CEREBRUM_MAIN_VAULT_ACCESS`, when non-blank, wins over the main vault's stored default access and locks it in both Access panels (`locked`, `env_var`, `shadowed` on the policy routes). The result is an immutable snapshot rebuilt, with every vault's config updated, after each write, so a change applies at once; this assumes one backend worker (the shipped image). Each changed field writes a `settings.changed` or `vault.preferences_changed` activity row (`{field, old, new}`) in the same locked transaction, whether or not the log is on.
- (admin) set access per account and per vault in Settings (Vault
      access), shown one block per vault with the default for everyone
      else, the admins, and a row per rule. The main vault's default is
      `CEREBRUM_MAIN_VAULT_ACCESS` when it is set (read-only in the Access
      panels, with its variable name), else the default saved in the app,
      else `write`. Instance settings shows the value in use
      (`GET /api/instance-settings`).
- (admin) create an agent account for one vault in one step (Agents):
      an ordinary account with the no-password marker and no linked
      identity, so it can't sign in (`AccountSummary.can_sign_in` is
      false), with a rule on the chosen vault, a `none` rule on the main
      vault unless that is the chosen one, and its first token, shown once.
      Agent accounts never count as break-glass admins. An admin can list
      and revoke any account's tokens, but mints tokens only for accounts
      that can't sign in, recording itself in `api_tokens.created_by`, so
      no admin can mint a credential that acts as a person. An agent
      account can't mint its own tokens (`POST /api/tokens` answers 403), so
      revoking a leaked agent token ends its access.
- The served page carries a content security policy (frontend
      `nginx-headers.conf`): everything from the page's own origin, inline
      styles allowed, images from other sites blocked unless
      `CEREBRUM_ALLOW_REMOTE_IMAGES=true`, no framing. Every answer has
      `Referrer-Policy`, `Permissions-Policy` and `nosniff`
      (`nginx-common-headers.conf`), and HSTS with `CEREBRUM_HSTS=true`. The font is bundled
      (`@fontsource-variable/atkinson-hyperlegible-next`). nginx gzips text,
      caches `/assets/` for a year and revalidates the page on every load.
      `CORS_ORIGINS` is empty in production unless set. REST search returns
      at most 200 ranked hits for a word search; a tags-only query lists
      every match.
- (admin) create, remove and restore vaults in Settings (Vaults) when
      `CEREBRUM_VAULTS_DIR` is set, with no restart: a name creates
      `<base>/<name>` (an existing folder is adopted), the list shows
      Indexing until the index is built (polled every 2 seconds only while
      one is indexing), Remove asks first and keeps the folder, rules and
      name, and Removed lists vaults with Restore. Vaults set in the
      environment are shown but can't be removed. A new vault has no rules,
      so only admins see it (rules default to `none` outside the main vault).
      Settings warns when the base folder isn't a mount. Offline sync skips a
      vault that isn't `ready`.
- (admin) keep an activity log, off unless `CEREBRUM_ACTIVITY_LOG` or the
      stored setting turns it on. While on, `activity.py`'s `record_activity` adds one row to the
      accounts database's `activity` table after each change has
      succeeded: note create, edit, move, delete, attachment and task
      changes over REST (`web` for a session, `api` for a token) and the
      MCP write tools (`mcp`), plus admin actions (access rules,
      tokens, invites, agents, deactivation, vault creation, removal and
      restore). A row holds the account,
      token, channel, vault, action, path and, for a move, the old path;
      `detail` holds ids, names and old paths only, never a token, invite
      or hash. A failed insert logs a warning and never fails the change.
      Rows are never rewritten, except that erasing an account takes its
      names out of them, and tokens and accounts are never
      deleted, so every row resolves to a named token and account, shown
      as "(revoked <date>)" or "(deactivated)". A daily task, running
      whether or not the file watcher does or the log is on, deletes rows
      older than the live retention (`CEREBRUM_ACTIVITY_RETENTION_DAYS` or
      the stored days; blank or 0 keeps everything) in batches of 1,000,
      reading it on each pass. Changes to settings are recorded
      whatever the switch says. `GET /api/activity` (filters: vault, account,
      times, action, path prefix, a move's old path included; cursor) and
      `GET /api/activity.csv` (streamed in pages of 500, formula-like
      cells prefixed with `'`) are admin-only and refused to a read-only
      token; Settings shows them under Activity log, and the two
      settings under Instance settings.
- (admin) log who reads which note of a vault, off by default
      (`read_logs`, `read_log.py`). Only an admin may switch it, not the
      vault's owner: whoever runs the server answers for watching its users.
      `GET /api/vaults` tells every reader (`logs_reads`), and the app says so
      above each note. It logs where a note's text is handed out whole (note,
      older version, proposal, attached document, move, restore), once per
      account, token and note in 10 minutes, and not what search shows of it.
      The web app's vault sync sends `X-Offline-Copy`, which makes one entry
      for the vault, without a path.
      Entries are `read` rows of the activity log, left out of it unless asked
      for, and kept 90 days at most.
- sign in with one OpenID Connect provider (Keycloak, Authentik, Pocket
      ID, Google, ...) configured by `OIDC_*` variables. The provider only
      proves identity: Cerebrum still issues its own sessions, and API
      tokens and MCP are unchanged. Identities are never matched to
      accounts by email or username -- an identity is linked only by
      redeeming an invite through the provider (which creates an account
      with no password) or by a signed-in user linking from Settings (which
      asks for their current password). One provider at a time. The flow
      is the authorization code flow with PKCE, `state` and `nonce`; the
      ID token must be signed with an asymmetric algorithm the provider
      advertises, and its issuer, audience and expiry are checked. The
      redirect URI is built from the request's `Host` and
      `X-Forwarded-Proto` (nginx sends both for `/api/`; behind
      an outer proxy that handles HTTPS, such as Tailscale serve or Caddy,
      nginx passes on that proxy's `X-Forwarded-Proto` instead of its own
      `http`), so
      every origin people use must be registered at the provider as an
      exact URI.
- `CEREBRUM_ADMINS_USE_EVERY_VAULT=false` parts reading a vault from managing
      it: `vault_role` treats an admin like others, unless asked `to_manage`. An
      admin can't give themself a rule, but can read for up to 24 hours with a
      reason (`accounts/emergency.py`, table `emergency_access`); its log entry is
      written in the same transaction and whatever the log's switch says. Only a
      variable, as it is about the people who could change it in the app. It is no
      barrier to whoever runs the server or makes accounts, and is not described as
      one
- Other provider groups can have a rule on a vault, up to `write`
      (`accounts/groups.py`, tables `group_rules` and `group_members`). An
      account's list of groups is replaced at each provider sign-in and good for
      `OIDC_GROUP_ACCESS_DAYS`, as a token never signs in. A group only adds to the
      vault's default, and an account's own rule comes before both: if a group could
      take access away, a list that ran out would give it back. Not copied into
      `vault_rules`: a copy could not be told from a rule set by hand
- (optional) `OIDC_ADMIN_GROUP` makes members of a provider group admins
      and removes admin from non-members, at each provider sign-in. A
      demotion that would leave no active admin with a password is skipped
      and logged. A change at the provider takes effect only at that
      person's next provider sign-in: sessions, password sign-in and API
      tokens carry on, so deactivate the account to remove someone at once.
- (optional) `AUTH_PASSWORD_LOGIN=false` makes the provider the way in:
      invites can only be redeemed through it, and a non-admin who has
      linked an identity can no longer sign in with a password. Admins
      keep their password as break-glass for a provider outage, and
      accounts not yet linked can still sign in with theirs, so they can
      link. Ask everyone to link before turning it off.
- **Not built:** sign in with the provider from the installed iOS home-screen app:
      the provider page opens in Safari, which keeps its own cookies, so
      the sign-in lands in Safari instead of the app. Use the site in
      Safari, or a password where password login is still open. (Android
      and the desktop app: see the identity-provider page's known limits in
      the docs.)
- waiting after repeated wrong passwords, per address and account and per
      address (`accounts/throttle.py`), never a lock on the account, which
      would let anyone keep its owner out. Counted in the database, for
      all server processes together; 429 with
      `Retry-After`. A wrong username costs the same time as a wrong
      password (dummy Argon2 hash) and waits the same.
- the session cookie is `Secure`, under the name `__Secure-refresh_token`,
      for a browser that comes in over HTTPS, and `refresh_token` over plain
      HTTP; `AUTH_COOKIE_SECURE` forces one or the other. Each refresh moves
      the session to the name that fits.
- a native desktop app (Linux, macOS and Windows, `desktop/`) as an alternative to a
      browser tab -- a Tauri v2 window pointed at a configured server URL,
      not a second deployment. Reuses the existing self-hosted server and
      cookie login unchanged; see [§7 Tech stack](#7-tech-stack) for the
      CORS/capability decisions this required. Personal use only for now:
      no installer signing or notarization, no auto-update (see
      [Known gaps](#10-known-gaps--future-work)).

### Editing experience

- render ` ```mermaid ` fenced blocks as diagrams in the preview,
      following the light/dark theme; an invalid diagram shows mermaid's
      parse error with its source underneath, never a blank space.
- see whether they have unsaved changes
- save via a keyboard shortcut (e.g. Cmd/Ctrl+S) -- a window-level
      keydown listener on `NoteViewPage` (not a CodeMirror keymap, so it
      fires regardless of where focus is on the page), calling
      `preventDefault()` to suppress the browser's native save-page
      dialog.

### Attachments

- embed an image in a note -- pasted images render inline in the
      preview, scaled down to the reading column when wider than it,
      via an authenticated fetch + blob URL (`<img src>` can't
      carry an `Authorization` header, and a URL-embedded token would leak
      into browser history/logs)
- paste/upload an image into a note -- pasting an image from the
      clipboard while editing uploads it, saves it under the note's
      sibling `.attachments/` folder (content-addressed by SHA-256 hash,
      so identical pastes dedupe), and inserts `![](relative/path)` at the
      cursor. A file can also be dropped on the text or
      chosen with **Attach a file**.
- attach a document -- PDF, Word, Excel, PowerPoint and CSV, checked by
      content -- as a link. Everything in an `.attachments/` folder but an
      image is served with `Content-Disposition: attachment`, so an HTML page
      someone puts there never runs on Cerebrum's address. Outside such a
      folder only images are served: a spreadsheet lying in the vault may be
      nobody's to read.

### Daily workflow & automation

Sourced from a landscape scan of Obsidian, Notion, Logseq, Roam, and the
2026 AI-native wave (Tana, Mem, Reflect) against Cerebrum's existing
feature set and product identity (self-hosted, plain markdown, note-level
links -- not block-level, not a team database tool). Ordered by fit +
how consistently each was cited as high-value across that research.

- one-click "today's note" -- a "Today" button in the sidebar (before
      "+ New note") opens today's note, creating it with a
      `# <full date>` heading if it doesn't exist yet -- never overwrites
      an existing one. Path is `<folder>/<YYYY-MM-DD>.md`; `<folder>`
      defaults to `daily` and is configurable on the server via
      `CEREBRUM_DAILY_NOTE_FOLDER` or the vault's stored preference (see
      [configuration reference](website/docs/reference/configuration.md)). The date is always the *browser's* local calendar
      day, never the server's or UTC -- a self-hosted server can run in a
      different timezone than the browser opening it, so using the
      server's clock could silently pick the wrong day near midnight.
- note templates -- a template is an ordinary note under a
      configurable vault folder (default `templates`,
      `CEREBRUM_TEMPLATES_FOLDER` or the vault's stored preference -- see
      [configuration reference](website/docs/reference/configuration.md)). A template directly under
      that folder is *global* (offered for any new note); one in a
      subfolder is *scoped* to that subfolder's name and is prioritized
      for a matching target folder, but never hidden for others. The
      "+ New note" flow only shows a template picker when a relevant
      template exists -- with none, note creation is unchanged. Picking a
      template copies its body and frontmatter into the new note, except
      `title`/`created`, which are stripped so the new note gets its own
      instead of inheriting the template's. The web app fills in `{{title}}`,
      `{{date}}` and `{{time}}`, the last two with an optional format
      (`lib/dateFormat.ts`, the language of `daily_heading` too).
      **Known trade-off:** template notes are ordinary vault notes with no
      exclusion mechanism, so they currently appear like any other note in
      search, tags, the sidebar tree, the Graph view, Backlinks, and MCP
      tools. The task lists are the exception: they leave the templates
      folder out, since templates hold example checkboxes. Obsidian's
      Templater is consistently the top-cited "must-have" plugin in the
      research this item is sourced from.
- a working task list -- the `/tasks` page gathers every markdown
      checkbox (`- [ ]`/`* [ ]`/`+ [ ]`) across the vault, mirroring
      Obsidian's Tasks/Dataview-query pattern. Extraction skips
      checkbox-shaped text inside a fenced code block, and the lists
      leave out notes under the templates folder. On it you can:
      - add a task: an add box appends `- [ ] <text>` to today's daily
        note (the browser's local day, as for the Today button), creating
        the note if missing. A task added during the visit stays listed,
        marked "Outside the current filters", when the filters would
        hide it.
      - tick and untick: a checkbox per task writes or removes a
        `✅ YYYY-MM-DD` done marker (the Obsidian Tasks plugin's format,
        dated by the browser's local day) on that one line only, through
        `POST /api/tasks/done`. The row stays with **Undo** for 5 s. A
        line that no longer holds the task is refused: nothing is
        written, the user is told, and the list reloads.
      - switch between **Open** (grouped by note) and **Done** (tasks
        ticked in the last 14 days, newest first, grouped by day). A
        task ticked without a marker (typed `[x]`) has no date and isn't
        in Done.
      - filter both lists by the shared tag selection (chips with
        Clear, the same selection as the front page and the search box),
        a folder (subfolders included) and words in the task text; all
        applied in the browser.
      - read the task text as inline markdown, and open a task at its
        line: `/notes/<path>?line=N` scrolls the preview to it and
        highlights it while that line still holds a task, and otherwise
        opens the note at the top with a notice.
      The add box and checkboxes are disabled offline and hidden on a
      read-only vault; the last loaded lists stay readable offline (the
      vault sync caches both). The lists refetch when the window returns
      to the foreground. Checkboxes in a note's preview tick and untick
      the same way, while the note has no unsaved edits ("Save first"
      otherwise).
- a board of task notes -- `/board` shows `GET /api/board`: the notes a search
      finds (`type:task`, or `query` of a `type: board` note) in a column for
      each value of a property (`status`, or `group_by`). A card is a note and
      its path the id; there is no other storage. A move is
      `PATCH /api/notes/{path}/properties` with the version the card was
      shown with, so of two people moving one card, one gets 412. Taking a
      card is the same write of `assignee`. A card whose file changed since it
      was indexed has an empty version, which no write matches.
- a review list -- the `/review` page shows both lists of
      `GET /api/reviews`; **Reviewed** reads the note's version and sets
      `reviewed` to the client's today. Maintainers edit the review period there.
- **Not built:** AI-assisted features -- auto-linking, semantic search, or Q&A over
      the vault. The clearest 2026 industry differentiator (Tana, Mem,
      Reflect), but a materially bigger strategic bet than the three
      above: it introduces LLM/API-key integration and a new class of
      product decisions (which provider, cost model, data sent off-host)
      that haven't been made yet. **Deliberately deferred** (2026-08-12
      dedicated planning pass): the motivation was competitive/
      future-proofing, not a concrete failure of the existing lexical
      search (FTS5 prefix-OR + weighted bm25, see [API surface](#5-api-surface)),
      and the dev vault is 33 notes -- a scale where keyword search over
      titles/bodies essentially never loses a note in the noise. Every
      path also carries a real, non-speculative cost: cloud embeddings
      mean ongoing $ and the first precedent of vault content leaving the
      host (a real departure from cerebrum's self-hosted framing,
      [Known gaps](#10-known-gaps--future-work)'s "server-centralized by
      design" note); a local embedding model means a heavier backend
      container and materially worse ranking quality; a swappable
      interface means building and maintaining both for a feature nothing
      is currently asking for. Revisit when either holds: the vault
      grows to a scale where keyword mismatch plausibly loses notes in
      practice (rough order of magnitude: hundreds of notes, not tens),
      or a concrete lexical-search miss is actually hit. At that point,
      auto-linking, semantic search, and Q&A should be scoped as three
      separate items, not one -- Q&A is a consumer of semantic search
      (retrieve-then-answer), and auto-linking is a second, independent
      consumer; none of the three is a subset of another.

### Reliability

- notes stay valid plain markdown even if the app breaks (by design)
- never lose a note's text to a killed server, a power cut or a full disk: a note or an
      attachment is written to a hidden file beside it (`.cerebrum-*.tmp`),
      which then takes its place with the owner and permissions of the old
      one (`whole_files.py`). It is written over in place where that can't be
      done: a file with a second hard link, one mounted by itself, or a
      folder, owner or file system that doesn't allow it. The text is on the
      disk before it takes the place of the old one, so after a power cut a
      note has the new text or the old one. A save gives the file a new
      creation time, which some tools sort by
- see edits made outside the app (e.g. vim, a sync tool) reflected
      without restarting the server -- a background watcher (`watchfiles`)
      keeps the index in sync in near real-time, backed by a periodic
      backstop rescan. A note the index already has as it is now, such as
      one just saved in the app, isn't indexed again. An external
      rename/move is detected (by
      content-hash match, whether its delete and create land in the same
      debounce batch or separate ones within a bounded window) and
      link-preserving the same way an in-app rename is, including
      relocating its attachment folder; see
      [Known gaps](#10-known-gaps--future-work) for the narrower
      constraints that remain. In read-only mode a rename is indexed as a
      delete plus a create instead: links in other notes stay exactly as
      the owning tool wrote them, and no attachment folder is moved.
- see notes created or changed while the window was in the
      background (another device, an MCP client, a file edited on disk)
      in the sidebar when the window comes back to the foreground -- the
      note list refetches on `focus` and on `visibilitychange` to
      visible, so a long-lived window (the desktop app, an installed PWA)
      that never reloads still picks them up. No polling and no push
      channel: a window that stays in the foreground while notes change
      underneath it still needs a manual reload. A failed background
      refresh keeps the last good list rather than replacing the sidebar
      with an error, and an older response never overwrites a newer one.
      Only the list refreshes: an open note's content does not.

## 10. Known gaps / future work

- **External rename detection has a bounded time window and doesn't
  handle a combined rename+edit.** A note renamed/moved outside the app
  (`mv old.md new.md`, an editor's save-as, a sync tool's atomic rename
  or a slower copy-then-delete across two separate filesystem
  operations) is detected by the filesystem watcher via content-hash
  matching and repointed the same way an in-app rename
  (`POST /api/notes/{path}/move`) already is -- including relocating its
  `.attachments/` folder -- whether the delete and create land in the
  same debounce batch or separate ones, as long as they're within
  `WATCHER_RENAME_PAIRING_WINDOW_SECONDS` (default 30s) of each other. A
  rename split across a longer gap than that falls back to independent
  delete+create, as does a combined rename+edit (the renamed note's
  content also changed in the same operation) -- only exact content-hash
  matches are detected, not fuzzy/similarity matching. The pending-match
  state is in-memory only; a backend restart mid-window loses any
  in-flight pairing.
- **Accounts created through the OpenID Connect provider have no password
  and no way to get one.** If the operator changes `OIDC_ISSUER` or turns
  the provider off, those accounts can't sign in until a "set a
  password" flow exists: an admin's reset link is only for an account that
  has one. Also not built yet:
  several providers at once, creating accounts on first provider sign-in
  without an invite, single logout at the provider, and an admin view of
  which accounts are linked.
- **A separate set of accounts needs a second instance** with
  `CEREBRUM_VAULT_READ_ONLY=true` over the same vault folder and a database of its
  own. While the vault holds the accounts file of a main instance of 0.10, create an
  empty file at the second one's `CEREBRUM_AUTH_DB_PATH`: startup otherwise
  can't tell whose accounts those are, and refuses.
- **Vault access is set per vault,** for an account or a provider (OIDC) group.
  Invites carry no access: the admin sets rules once the account
  exists. There are no per-folder rules. The web app, the MCP
  tools, the graph and tasks show one vault at a time; only
  `GET /api/search-vaults` reads several. Vaults in
  `CEREBRUM_VAULTS` are configuration and need a restart to add or remove;
  vaults created in the app (`CEREBRUM_VAULTS_DIR`) don't. A removed vault's
  offline copy stays on a device until that device's next online sync
  deletes it, or until someone logs out there.
- **The watcher still watches hidden folders.** `watchfiles` filters events
  in Python after its native watcher has seen them, so inotify watches
  (or polling) still cover `.git/objects` in a git checkout; only the
  resulting events are dropped. A very large `.git` may need a higher
  `fs.inotify.max_user_watches`. Markdown links inside hidden notes are
  also no longer rewritten when the note they point at moves.
- **No CRDT / offline-first sync.** Intentional: cerebrum is
  server-centralized by design, not a distributed local-first system.
- **Frontend request/parameter types stay hand-kept for non-JSON
  contracts.** `frontend/src/types/note.ts` and `types/auth.ts` are
  generated from the backend's OpenAPI schema (`make generate-api-types`,
  checked by CI), so response shapes can no longer silently drift. This
  doesn't cover endpoints whose request body isn't a JSON-typed
  contract today -- `PUT /notes/{path}`'s raw-markdown body and
  `POST /attachments`'s raw-bytes body -- those stay untyped by design.
- **Mermaid diagrams render offline only if they were rendered online
  first.** The mermaid chunks (~5 MB) are cached on first use rather than
  precached, so installing the PWA stays as light as before; a vault
  opened offline for the first time shows diagrams as their source with
  a load error.
- **`npm audit` flags a high-severity advisory in `react-router`** (RSC-mode
  CSRF bypass). Not applicable here — this app uses plain client-side
  routing, not React Router's RSC/framework mode. Revisit if that changes.
- **The task list (`/tasks`) has no priorities or repeating tasks, and only
  shows a due date**: `due 2027-01-15` (or Obsidian's 📅) at the end of a task
  becomes a label in the browser (`lib/due.ts`), not something to sort or
  filter by. A task note on the board has those. Sub-tasks are listed one by
  one, not grouped under their parent by indentation. Adding and ticking
  need a connection to the server (offline, the lists are read-only). A task
  ticked by typing `[x]` without a done marker has no date, so the Done tab
  doesn't list it. Notes under the templates folder are left out of both
  lists, but example checkboxes written outside it and outside a code block
  still show up as tasks.
- **The desktop app (`desktop/`) is personal-use scope.** The release
  workflow builds a `.deb`, an `.rpm`, a universal `.dmg` and a Windows
  setup `.exe` and attaches them to each GitHub Release, with build
  provenance attestations. Nothing is signed with a publisher identity:
  the macOS app is ad-hoc signed and not notarized, so Gatekeeper blocks
  its first launch until the user allows it in Privacy & Security, and
  the Windows installer is unsigned, so SmartScreen warns once (the
  docs' desktop app page has both steps); fixing either needs a paid identity. The
  Windows build is verified only by the CI smoke test (install, launch,
  health check, page load), not by hand on Windows 10 or 11. No
  auto-update, no app store or package repository.
  A navigation-failure gap is
  also accepted: the health-check and the subsequent navigation are two
  separate steps, so a server that drops in the narrow window between
  them can still strand the user on WebKitGTK's raw error page with no
  in-app retry -- Tauri v2 has no native page-load-failure event to
  detect this, and it wasn't judged likely enough to warrant a Rust-side
  navigation-failure handler for v1.
- **Mobile support is responsive web plus an installable PWA.** The React
  app is responsive below a 768px breakpoint (bottom bar, off-canvas
  drawer, 44px touch targets, full-screen modals) and installs to a phone's home
  screen as a PWA over a browser-trusted origin. Native shells (Tauri
  Android/iOS, Capacitor) are deferred, not rejected -- same personal-use,
  additive-later stance as the desktop app's missing signing above. Offline
  *editing* on mobile is out of scope: the shell and last-synced vault
  cache for reading, but the app stays a thin client to one server,
  consistent with the "No CRDT / offline-first sync" bullet above.
