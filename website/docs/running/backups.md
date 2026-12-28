# Backups

The [backup command](#taking-a-backup) puts your notes and the database in one archive.
Keep the **`.env` file** and, if you have one, the **override file** with it. With the
install script, all are in `~/cerebrum-server`.

| What | Where | Why |
|---|---|---|
| Your notes and images | `vault/` | They are the notes. |
| The database | PostgreSQL, in the Docker volume `cerebrum_database` | Accounts, password hashes, sessions, API tokens, invites and the [note history](note-history.md). It can't be rebuilt. |
| Settings and secrets | `.env` | Holds `AUTH_JWT_SECRET`, `AUTH_SETUP_TOKEN`, the database's password and, if you use one, `OIDC_CLIENT_SECRET`. |
| The search index | `data/index.sqlite3`, or `vault/.cerebrum/index.sqlite3` | Not needed: Cerebrum rebuilds it from the notes. The same goes for the folder `index.sqlite3-words` beside it. |

The note history is no backup by itself, as it is on the same disk as the notes. A copy
of the folders alone has no accounts and no history.

!!! warning "Keep backups private"
    The archive and `.env` hold login secrets. Store copies where
    only you can read them.

## Taking a backup

This makes one archive while Cerebrum runs. In the install folder:

```sh
(umask 077; cp .env ~/cerebrum-backup-$(date +%F).env &&
docker compose exec -T backend python -m cerebrum.backup > ~/cerebrum-backup-$(date +%F).tar.gz)
```

It holds the notes and files of every vault, also those made in the app and those
removed there but not deleted, and the database with the accounts and the note history as
of one moment. The search index is left out. `.env` is
copied beside it, as Cerebrum can't see that file; copy `compose.override.yaml` (in a
hand install `docker-compose.override.yml`) too if you have one. The `umask 077` keeps
both readable only by you.

A table over 16 MB, such as that of a long note history, is first copied to the
container's `/tmp`, so that needs as much free space.

When something can't be read, the command says what, and ends with an error after it
has written the rest. So check that it succeeded before you delete an older backup.
People can go on writing meanwhile: each file is copied whole, as it was at one moment.
A note moved or renamed during the copy can be in the archive twice, under the old name
and the new one. A link to a place outside the vault is copied as a link, without what
it points to.

In the archive the main vault is `vault/`, any other `vaults/<name>/`, and what is kept
outside the vaults is `data/`: the folders the install script makes. The
database is in `data/database/`, a file for each table. A history that 0.10 kept and that
isn't in the database yet is where it was, or in `other/<name>/`.

The notes are plain files, so any other backup tool works on them too. Only the
database needs the command. Don't copy the files of its Docker volume while it runs:
they may be caught mid-write.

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
`exclude` keeps the search index out of it, and an old accounts file of 0.10. Then commit from `cron` or a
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

This puts an archive of the backup command back, on the same server or on a new one.
The archive can be of the version you install or an older one, from 1.0 on; for one of
0.10, see [below](#a-backup-of-010).

1. **On the same server,** stop Cerebrum in the install folder, and move the notes that
   are there aside:

    ```sh
    docker compose stop backend
    mv vault vault.before
    ```

    Do the same with `vaults/`, if there is one.

    **On a new server,** don't run the install script yet. Make the folder, put `.env` and
    the override file in it, and download the Compose file. In a hand install, clone
    the repository instead.

    ```sh
    mkdir ~/cerebrum-server && cd ~/cerebrum-server
    cp ~/cerebrum-backup-2026-12-28.env .env
    mkdir data
    curl -fsSLO https://github.com/piurizza/cerebrum/releases/latest/download/compose.yaml
    ```

2. Unpack the notes. The files of the database are left out, as the next step reads them
   from the archive:

    ```sh
    tar -xzf ~/cerebrum-backup-2026-12-28.tar.gz --exclude=data/database
    ```

3. Put the database back:

    ```sh
    docker compose run --rm -T backend python -m cerebrum.restore \
      < ~/cerebrum-backup-2026-12-28.tar.gz
    ```

    It fills the database completely or changes nothing, and says which. If there are
    accounts in it already, it refuses. To delete them, with the settings and the note
    history that are there now, add `--replace` after `cerebrum.restore`.

4. Start Cerebrum: `docker compose up -d`. It rebuilds the search index from the notes.

Do step 3 **before** the first start on a new server. A Cerebrum without accounts lets
whoever has the setup token in `.env` make the first one.

The database of the backup takes as much free space in the container's `/tmp` meanwhile
as it has in the archive when unpacked. A token or an account you removed after the
backup is there again: remove it once more.

With a [PostgreSQL server of your own](../reference/configuration.md#state-outside-the-vault),
the steps are the same: `CEREBRUM_DATABASE_URL` in `.env` says where the database goes. You
can also use its own tools, such as `pg_dump`, for the database. Take the notes at about
the same time, or the history has changes the notes don't.

### After going back to an older version

A newer Cerebrum may have changed the tables, and then an older one says so and doesn't
start. It can't replace that database either, so take a backup with the newer version,
empty the database, and restore the backup from before the update. This deletes
everything in the database that Compose runs:

```sh
docker compose stop backend
docker compose exec database psql -U cerebrum \
  -c 'DROP SCHEMA public CASCADE' -c 'CREATE SCHEMA public'
```

### A backup of 0.10

It has the accounts in a file, `auth.sqlite3`, and `cerebrum.restore` refuses it. Do
steps 1 and 2 and skip step 3. Then run the
[install command](../install/upgrade.md#upgrade-an-install-script-install), which adds
the password of the database to the old `.env`. In a hand install, add it
[yourself](../upgrade/1.0.0.md#upgrade), then start Cerebrum. It copies the accounts of that file into
the empty database, as in [the upgrade to 1.0](../upgrade/1.0.0.md). On the same server the
database isn't empty, so restore it with 0.10 or on a new server.

## Moving to another server

1. On the old server, stop the web server, so that nobody changes a note any more, and
   [take a backup](#taking-a-backup): `docker compose stop frontend`.
2. Follow the steps for a new server under [Restoring](#restoring).
3. If your user id differs there, update `CEREBRUM_UID` and `CEREBRUM_GID` in `.env`
   before step 3 (`id -u` and `id -g` print them), so Cerebrum can write to the vault.

Keep the same HTTPS address if you can: the phone app belongs to its address.
