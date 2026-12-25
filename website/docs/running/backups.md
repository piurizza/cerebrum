# Backups

Back up two things: the **vault folder** and the **`.env` file**. With the
install script, both are in `~/cerebrum-server`.

| What | Where | Why |
|---|---|---|
| Your notes and images | `vault/` | They are the notes. |
| The accounts database | `vault/.cerebrum/auth.sqlite3` | Accounts, password hashes, sessions, API tokens and invites. It can't be rebuilt. |
| Settings and secrets | `.env` | Holds `AUTH_JWT_SECRET`, `AUTH_SETUP_TOKEN` and, if you use one, `OIDC_CLIENT_SECRET`. |
| The search index | `vault/.cerebrum/index.sqlite3` | Optional: Cerebrum rebuilds it from the notes on every start. |

With [note history](note-history.md) on, `vault/.cerebrum/index.sqlite3-history/` holds
the older versions. It can't be rebuilt either. It is no backup by itself, as it
is on the same disk as the notes.

If you moved Cerebrum's state out of the vault (`CEREBRUM_AUTH_DB_PATH`), the
accounts database is in that folder instead, by default `data/`, and the
override file that mounts it (`compose.override.yaml` or
`docker-compose.override.yml`) is part of your setup. Back up both.

!!! warning "Keep backups private"
    The accounts database and `.env` hold login secrets. Store copies where
    only you can read them.

## Taking a backup

The notes are plain files, so any backup tool works on them. For a consistent
copy of the accounts database, stop the backend for the moment of the copy.
For example, in the install folder:

```sh
docker compose stop backend
(umask 077; tar -czf ~/cerebrum-backup-$(date +%F).tar.gz .env vault)
docker compose start backend
```

The `umask 077` keeps the archive readable only by you. With state moved out
of the vault, also add `data` and your override file: `compose.override.yaml`
for an install-script install, `docker-compose.override.yml` for a hand
install.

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
2. Put the vault folder back, **including** `vault/.cerebrum/auth.sqlite3`,
   and put `.env` back. If you moved state out of the vault, also put back
   the data folder (`data/auth.sqlite3`) and the override file.
3. Start Cerebrum: `docker compose up -d`. It rebuilds the search index from
   the notes.

Restore the accounts database **before** starting. If Cerebrum starts with no
accounts database, it creates an empty one, and the setup token in `.env`
works again for whoever has it.

## Moving to another server

Install Cerebrum on the new server, stop it, copy the vault folder and `.env`
over the new ones, and start it. If you moved state out of the vault, copy the
data folder and the override file too.

- If your user id differs on the new server, update `CEREBRUM_UID` and
  `CEREBRUM_GID` in `.env` (`id -u` and `id -g` print them), so Cerebrum can
  write to the vault.
- Keep the same HTTPS address if you can: the phone app belongs to its
  address.
