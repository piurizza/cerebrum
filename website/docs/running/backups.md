# Backups

Back up the **vault folder**, the **`.env` file** and, where there is one, the
**`data` folder** with its `compose.override.yaml`. With the install script, all are
in `~/cerebrum-server`.

| What | Where | Why |
|---|---|---|
| Your notes and images | `vault/` | They are the notes. |
| The accounts database | PostgreSQL, in the Docker volume `cerebrum_database` | Accounts, password hashes, sessions, API tokens and invites. It can't be rebuilt. |
| Settings and secrets | `.env` | Holds `AUTH_JWT_SECRET`, `AUTH_SETUP_TOKEN` and, if you use one, `OIDC_CLIENT_SECRET`. |
| The search index | `data/index.sqlite3`, or `vault/.cerebrum/index.sqlite3` | Optional: Cerebrum rebuilds it from the notes on every start. |

With [note history](note-history.md) on, the folder `index.sqlite3-history` next to the
search index holds the older versions. It can't be rebuilt either. It is no backup by itself, as it
is on the same disk as the notes.

Which place it is depends on `CEREBRUM_INDEX_PATH` in `.env`. The install script sets
it to `data/` since 0.9.0. Older installs and those made by hand have everything in
`vault/.cerebrum/`, unless you
[moved it](read-only-and-second-instance.md#move-cerebrums-state-out-of-the-vault).

!!! warning "Keep backups private"
    The accounts database and `.env` hold login secrets. Store copies where
    only you can read them.

## Taking a backup

This makes one archive while Cerebrum runs. In the install folder:

```sh
(umask 077; cp .env ~/cerebrum-backup-$(date +%F).env &&
docker compose exec -T backend python -m cerebrum.backup > ~/cerebrum-backup-$(date +%F).tar.gz)
```

It holds the notes and files of every vault, also those made in the app and those
removed there but not deleted, the accounts
database as of one moment, and the note history. The search index is left out. `.env` is
copied beside it, as Cerebrum can't see that file; copy `compose.override.yaml` (in a
hand install `docker-compose.override.yml`) too if you have one. The `umask 077` keeps
both readable only by you.

A note history over 16 MB is first copied to the container's `/tmp`, so that needs as much
free space.

When something can't be read, the command says what, and ends with an error after it
has written the rest. So check that it succeeded before you delete an older backup.
People can go on writing meanwhile: each file is copied whole, as it was at one moment.
A note moved or renamed during the copy can be in the archive twice, under the old name
and the new one. A link to a place outside the vault is copied as a link, without what
it points to.

In the archive the main vault is `vault/`, any other `vaults/<name>/`, and what is kept
outside the vaults is `data/`: the folders the install script makes. The accounts
database is in `data/database/`, a file for each table. A history kept
neither in its vault nor beside the accounts database is in `other/<name>/`.

The notes are plain files, so any other backup tool works on them too. Only the accounts
database and the history need the command, or a stopped backend
(`docker compose stop backend`) for the moment of the copy.

Copying while Cerebrum runs is usually fine for the notes, but the accounts
database may be caught mid-write.

## Older versions with git

A backup gives you the notes as they were at one moment. To go back to one note
of last Tuesday, turn on [note history](note-history.md), which also says who made
each change and restores a version in the app. Without it, a scheduled git commit
of the folder gives rough versions and an undo. In the install folder, once:

```sh
git init --bare notes.git
printf '.cerebrum/\n.trash/\n' > notes.git/info/exclude
```

The repository is beside the vault, so the notes stay plain files, and the
`exclude` keeps the accounts database out of it. Then commit from `cron` or a
timer, for example every hour, with your own path:

```sh
cd ~/cerebrum-server &&
git --git-dir=notes.git --work-tree=vault add -A &&
git --git-dir=notes.git -c user.name=notes -c user.email=notes@localhost \
  --work-tree=vault commit -qm "Notes"
```

When nothing changed, git says so and makes no commit. A vault folder that is a
git repository already needs only a line `.cerebrum/` in its `.gitignore`.

## Restoring

1. Stop Cerebrum: `docker compose down`.
2. Put `.env`, the vault folder, and the data folder and override file back, whichever
   of them you have. Move what is there aside first: an `auth.sqlite3-wal` of the
   newer database must not stay next to the older one. An archive of the backup
   command unpacks with `tar -xzf`. One of them holds `auth.sqlite3`: `data/` or `vault/.cerebrum/`.
3. Start Cerebrum: `docker compose up -d`. It rebuilds the search index from
   the notes.

Restore the accounts database **before** starting. If Cerebrum starts with no
accounts database, it creates an empty one, and the setup token in `.env`
works again for whoever has it.

### With the state in a Docker volume

With `data/` in [a volume](read-only-and-second-instance.md#keep-the-state-in-a-docker-volume-on-macos-and-windows),
nothing reads the unpacked folder `data/`. Between steps 2 and 3, empty the volume and
copy the folder into it, with your own `CEREBRUM_UID` and `CEREBRUM_GID` where they
aren't 1000. This deletes the accounts and the history now in the volume:

```sh
docker compose run --rm --no-deps --user 0 -v "$PWD/data:/old:ro" backend \
  sh -c 'test -f /old/auth.sqlite3 && find /data/cerebrum -mindepth 1 -delete &&
    cp -a /old/. /data/cerebrum/ && chown -R 1000:1000 /data/cerebrum'
```

## Moving to another server

Install Cerebrum on the new server, stop it, copy the vault folder, `.env`, and the data
folder and override file over the new ones, and start it. If the old server has no data
folder, delete the new one's `data` and `compose.override.yaml`: the copied `.env` says
that the accounts are in the vault folder.

- If your user id differs on the new server, update `CEREBRUM_UID` and
  `CEREBRUM_GID` in `.env` (`id -u` and `id -g` print them), so Cerebrum can
  write to the vault.
- Keep the same HTTPS address if you can: the phone app belongs to its
  address.
