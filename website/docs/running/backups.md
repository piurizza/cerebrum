# Backups

Back up the **vault folder**, the **`.env` file** and, where there is one, the
**`data` folder** with its `compose.override.yaml`. With the install script, all are
in `~/cerebrum-server`.

| What | Where | Why |
|---|---|---|
| Your notes and images | `vault/` | They are the notes. |
| The accounts database | `data/auth.sqlite3`, or `vault/.cerebrum/auth.sqlite3` | Accounts, password hashes, sessions, API tokens and invites. It can't be rebuilt. |
| Settings and secrets | `.env` | Holds `AUTH_JWT_SECRET`, `AUTH_SETUP_TOKEN` and, if you use one, `OIDC_CLIENT_SECRET`. |
| The search index | Next to it, `index.sqlite3` | Optional: Cerebrum rebuilds it from the notes on every start. |

With [note history](note-history.md) on, the folder `index.sqlite3-history` next to the
search index holds the older versions. It can't be rebuilt either. It is no backup by itself, as it
is on the same disk as the notes.

Which place it is depends on `CEREBRUM_AUTH_DB_PATH` in `.env`. The install script sets
it to `data/` since 0.9.0. Older installs and those made by hand have everything in
`vault/.cerebrum/`, unless you
[moved it](read-only-and-second-instance.md#move-cerebrums-state-out-of-the-vault).

!!! warning "Keep backups private"
    The accounts database and `.env` hold login secrets. Store copies where
    only you can read them.

## Taking a backup

The notes are plain files, so any backup tool works on them. For a consistent
copy of the accounts database, stop the backend for the moment of the copy.
For example, in the install folder:

```sh
docker compose stop backend
(umask 077; tar -czf ~/cerebrum-backup-$(date +%F).tar.gz .env vault data compose.override.yaml)
docker compose start backend
```

The `umask 077` keeps the archive readable only by you. Leave out `data` and
`compose.override.yaml` if you have none. In a hand install the override file is called
`docker-compose.override.yml`.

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
   of them you have. One of them holds `auth.sqlite3`: `data/` or `vault/.cerebrum/`.
3. Start Cerebrum: `docker compose up -d`. It rebuilds the search index from
   the notes.

Restore the accounts database **before** starting. If Cerebrum starts with no
accounts database, it creates an empty one, and the setup token in `.env`
works again for whoever has it.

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
