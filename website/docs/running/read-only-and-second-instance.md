# Read-only vault and a second instance

Cerebrum can serve a vault that another tool owns without ever writing to it:
a git repository a cron job keeps up to date, a folder Syncthing or iCloud
syncs, an Obsidian vault edited elsewhere. People browse, search and see the
graph, and AI assistants can read it, but nobody can change it through
Cerebrum. Cerebrum leaves no files in the vault either, so a `git pull` into
it never fails on changes Cerebrum made.

## Move Cerebrum's state out of the vault

The install script has done this since 0.9.0: if your install folder has
`data/index.sqlite3`, go on to [read-only mode](#turn-on-read-only-mode).

Otherwise Cerebrum keeps its search index in `vault/.cerebrum/`. Read-only mode needs
it outside the vault, and you may want that anyway, for example when the vault is a git
repository. In the install folder:

```sh
docker compose down
mkdir -p data                               # as yourself, so Cerebrum can write
```

If this install was once on 0.10, its old accounts and [note history](note-history.md) are
in `vault/.cerebrum/` too. Move them along:

```sh
mv vault/.cerebrum/auth.sqlite3* data/
mv vault/.cerebrum/index.sqlite3-history data/   # if it is there
```

Then:

1. Add the data mount in an override file next to the Compose file, so
   updates don't overwrite it: `compose.override.yaml` for an install-script
   install, `docker-compose.override.yml` for a hand install.

    ```yaml
    services:
      backend:
        volumes:
          - ${CEREBRUM_DATA_HOST_PATH:-./data}:/data/cerebrum
    ```

    Docker Compose reads the override file on its own, and so does the
    install script when it updates.

2. In `.env`:

    ```sh
    CEREBRUM_INDEX_PATH=/data/cerebrum/index.sqlite3
    CEREBRUM_AUTH_DB_PATH=/data/cerebrum/auth.sqlite3
    ```

3. `docker compose up -d`.

The index is rebuilt from the notes at its new path.

## Keep the search index in a Docker volume on macOS and Windows

Docker Desktop shares your folders with the container through a layer that databases
don't get on with as well as with a disk. The notes are fine there, and the accounts and
the history are in a volume of Docker's own already. While the search index is in a
shared folder, one server process answers all requests, as several would damage it. With
the index in a volume too, up to four do, which helps when several agents search at once.

1. Move the state out of the vault, as above, so that it is in `data/`.
2. In the override file, use a volume in place of the folder:

    ```yaml
    services:
      backend:
        volumes:
          - cerebrum-data:/data/cerebrum
    volumes:
      cerebrum-data:
    ```

3. Give it to Cerebrum's user, with the old accounts of 0.10 where there are any. Use your own `CEREBRUM_UID` and `CEREBRUM_GID` from `.env`
   where they aren't 1000:

    ```sh
    docker compose stop backend
    docker compose run --rm --no-deps --user 0 -v "$PWD/data:/old:ro" backend \
      sh -c 'cp -a /old/. /data/cerebrum/ && chown -R 1000:1000 /data/cerebrum'
    docker compose up -d
    ```

4. Check that you can sign in, then move the folder `data/` somewhere else.

`docker compose down -v` deletes every volume, also that of the database with the accounts.

## Turn on read-only mode

1. Move the state out of the vault, as above.
2. Set `CEREBRUM_VAULT_READ_ONLY=true` in `.env`.
3. Optionally, mount the vault read-only too. In the same override file,
   under the backend:

    ```yaml
        volumes:
          - ${CEREBRUM_DATA_HOST_PATH:-./data}:/data/cerebrum
          - ${CEREBRUM_VAULT_HOST_PATH:-./vault}:/data/vault:ro
    ```
4. `docker compose up -d`.

For example, a vault that a cron job updates from git every five minutes:

```sh
*/5 * * * * git -C /srv/team-notes pull --ff-only --quiet
```

What changes:

- the web app shows "This vault is read-only" and hides **Today**,
  **+ New note**, **Edit**, **Rename** and **Delete**;
- the note-writing parts of the API answer 403;
- [MCP](../agents/mcp-tools.md) offers only its reading tools;
- a rename that arrives with a pull is indexed as a delete plus a new note, so
  links in other notes stay exactly as the owning tool wrote them;
- accounts, sign-in and API tokens work as usual.

## A read-only second instance

If the second vault is just for you, such as separate notes or a read-only
folder another tool owns, you don't need a second instance: serve it as an
extra vault behind your own login. See [Several vaults](several-vaults.md).

To let people or assistants only read a vault that your main Cerebrum writes
to, you don't need one either: give their accounts **Read** on it, or give an
assistant a read-only token; see
[Vault access and agents](agents-and-access.md).

To keep a fully separate set of accounts instead, run a second Cerebrum over
the same vault folder in read-only mode. It has its own folder for state, its
own ports, its own accounts and its **own secrets**:
with the same `AUTH_JWT_SECRET`, a sign-in on one instance would be accepted by
the other, as whichever account has the same number there.

1. Install it with the install script, in its own folder and on its own ports.
   Don't register an account yet.

    ```sh
    curl -fsSL https://github.com/piurizza/cerebrum/releases/latest/download/install.sh \
      | CEREBRUM_INSTALL_DIR=~/cerebrum-readonly CEREBRUM_PORT=7821 CEREBRUM_HTTPS_PORT=7822 sh
    ```

    The script generates new secrets for it. Never copy the main instance's
    `.env`.

2. Stop it: `docker compose down` in `~/cerebrum-readonly`. It has a database of its own.
   If the main vault was once on 0.10, its `.cerebrum` folder may still hold
   `auth.sqlite3`, the old accounts. An empty file keeps this instance from asking for
   them:

    ```sh
    cd ~/cerebrum-readonly && touch data/auth.sqlite3
    ```

3. In `~/cerebrum-readonly/.env`, point it at the main vault and turn on
   read-only mode:

    ```sh
    CEREBRUM_VAULT_HOST_PATH=/home/<you>/cerebrum-server/vault
    CEREBRUM_VAULT_READ_ONLY=true
    ```

    Use the main vault's full path.

4. Start it with `docker compose up -d`, open it on its own port, and register
   with this instance's own `AUTH_SETUP_TOKEN` from its `.env`.

To upgrade it later, run the install command again with the same
`CEREBRUM_INSTALL_DIR=~/cerebrum-readonly` in front of `sh`.

Everyone on this instance can only read, admins included. On the main
instance, use [vault access rules](agents-and-access.md) for that instead.
