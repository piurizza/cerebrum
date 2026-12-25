# Note history

Cerebrum can keep every version of every note: what each save changed, when,
and which account made it. It is off by default.

!!! note "No screen for it yet"
    Cerebrum records the history, but you can't see or restore an older version
    in the app yet. Until then, [read it with git](#reading-it).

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
vault in the app, the history folder stays as it is: delete it yourself.

!!! warning "Removed text lives on"
    A password that you delete from a note, or a note that you delete for good
    from the trash, stays in the history until its versions are dropped. To erase
    it at once, stop Cerebrum and delete the history folder. That removes every
    note's history.

## Where it is

In a folder next to the vault's search index: by default
`vault/.cerebrum/index.sqlite3-history/`. Your notes stay plain files. If the vault is a
git repository of your own, this one doesn't touch it: keep `.cerebrum/` ignored
there.

Outside Docker, Cerebrum needs the `git` program. Without it, notes are saved as
usual, no history is kept, and the server log says so.

## Reading it

With git on the machine that holds the vault folder, from the folder above
`vault/`:

```sh
# Every version of one note, with the changes
git --git-dir=vault/.cerebrum/index.sqlite3-history/notes.git log -p main -- projects/plan.md

# One older version, by the name the log gives it
git --git-dir=vault/.cerebrum/index.sqlite3-history/notes.git show 1a2b3c4:projects/plan.md
```

Only read it: a commit made by hand can confuse Cerebrum.
