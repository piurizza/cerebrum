# Note history

Cerebrum can keep every version of every note: what each save changed, when,
and which account made it. It is off by default.

## Turning it on

In `.env`:

```sh
CEREBRUM_HISTORY=true
```

Then run `docker compose up -d`. The history starts with the notes as they are
at that moment.

With several vaults, a vault's `history` key in `CEREBRUM_VAULTS` turns it on or
off for that vault. A read-only vault never has a history.

## What is kept

- **Every save** through the app, the API or an assistant: one version each, with
  the account's number and how it came in (`web`, `api` or `mcp`). Moves,
  restores, ticked tasks and deletes too.
- **Changes by other programs**, such as an editor or a sync tool. Cerebrum looks
  for them every 5 minutes (`WATCHER_BACKSTOP_INTERVAL_SECONDS`), so two changes
  in between count as one, and it can't tell who made them.
- **Not images**, and not hidden files.

## How long

A replaced version is dropped after 365 days. `CEREBRUM_HISTORY_RETENTION_DAYS`
changes that, and `0` keeps every version. The current text of a note always
stays.

This happens only while the history is on. When you turn it off, or remove the
vault in the app, the history stays as it is until you
[delete it](#deleting-a-history).

!!! warning "Removed text lives on"
    A password that you delete from a note, or a note that you delete for good
    from the trash, stays in the history until its versions are dropped. To erase
    it at once, [delete the history](#deleting-a-history). That removes every
    note's history.

### Deleting a history

If this install once kept a history with 0.9 or 0.10, first delete the folder
`index.sqlite3-history` in `data/` or `vault/.cerebrum/`, or beside that vault's own
index. Otherwise the next start copies it again.

Then, in the install folder:

```sh
docker compose stop backend
docker compose exec database psql -U cerebrum \
  -c "DELETE FROM histories WHERE vault = '@main'" -c 'VACUUM FULL note_versions'
docker compose up -d
```

`@main` is the main vault, whatever its name. For another vault, put its name there.
`SELECT vault FROM histories` lists them all, also those of vaults that are gone.

`VACUUM FULL` clears the text from the database's files. The text of a version that was
dropped for its age can stay in them until PostgreSQL uses that space again. Backups keep
what they have.

## Where it is

In the PostgreSQL database, with the accounts, by vault. The main vault keeps
its history when you rename it. Another vault that gets a new name in `CEREBRUM_VAULTS`
starts a new one, and so does a name that comes to mean another folder. Your notes stay
plain files.

Until 1.0 it was a file, `history.sqlite3` in the folder `index.sqlite3-history` next to
the vault's search index. The first start with the history on copies it into the
database, and leaves the file as it is. A note whose path is longer than 2,000 bytes has
no history.

A version is kept as what is different from the one before it, so a small change to a
long note takes little space. The tables are therefore not made to be read by other
programs: use the app or the API. To copy it while Cerebrum runs, use the
[backup command](backups.md).

When the old file can't be copied or a version can't be written, notes are
saved as usual, no versions are kept, and the server log says so.

## Reading and restoring

You need write access to the vault, as for the trash: an older version can hold
what was removed since. Everyone with write access sees who made each change.

Open a note and select **History** in its **⋯** menu. The list has every version, the newest first,
with who saved it. Select one to see how it differs from the note now, and
**Restore this version** to save it again. That is a new version, so nothing is
lost.

A note that was deleted is in **Settings**, **Trash**. One that isn't in the trash
any more is listed below it, under *Only in the history*, and its last text can be
restored. Images are not in the history, so they don't come back. A note that
another program renamed, such as Obsidian, is listed there under its old path too:
Cerebrum sees a deleted note and a new one.

### With the API

`$TOKEN` is an [API token](accounts.md) that isn't read-only.

```sh
# The versions of a note, the newest first
curl -H "Authorization: Bearer $TOKEN" \
  https://notes.example.com/api/notes/projects/plan.md/history

# The text of one, by the id and path the list gives
curl -H "Authorization: Bearer $TOKEN" \
  https://notes.example.com/api/notes/projects/plan.md/history/ID

# Restore it. base_version is the note's version now, or null when it was deleted
curl -X POST -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id": "ID", "base_version": null}' \
  https://notes.example.com/api/notes/projects/plan.md/history/restore
```

The list follows a note when it was moved: each version says which `path` the note
had. To restore one from another path, send that as `path` too. Times are in UTC.

### Following changes

A script can ask what changed since it last looked, instead of reading every note.
Any account that may read the vault can.

```sh
# 1. Take a cursor. Then read the notes you need.
curl -H "Authorization: Bearer $TOKEN" https://notes.example.com/api/changes

# 2. Later, pass the last cursor you got
curl -H "Authorization: Bearer $TOKEN" \
  "https://notes.example.com/api/changes?after=CURSOR"
```

Each answer has the changes, the oldest first, and the next `cursor`. When `more`
is `true`, ask again at once. A move is two changes: the old path is gone, the new
one is there. Changes by other programs come when Cerebrum finds them, within 5
minutes. An answer of `410` means the cursor is older than what the history keeps:
take a new one first, then read the notes again. With read access you see changes
from your first cursor on, without account names.
