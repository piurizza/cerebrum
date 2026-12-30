# Troubleshooting

Most problems show up in the server's log. In the install folder:

```sh
docker compose ps
docker compose logs --tail 50 backend
```

## Installing and starting

### The install script says a port is in use

Another program uses 7811 or 7812.

- **First install:** run the installer again with two free ports:

    ```sh
    curl -fsSL https://github.com/piurizza/cerebrum/releases/latest/download/install.sh \
      | CEREBRUM_PORT=7821 CEREBRUM_HTTPS_PORT=7822 sh
    ```

- **Existing install:** change `CEREBRUM_PORT` and `CEREBRUM_HTTPS_PORT` in
  `.env` and run `docker compose up -d` in the install folder.

### "Permission denied" on the vault, or notes can't be saved

The vault folder belongs to root, usually because Docker created it when it was
missing. Give it back to your user, then restart:

```sh
sudo chown -R "$(id -u):$(id -g)" vault
docker compose restart backend
```

If `id -u` isn't 1000, also set `CEREBRUM_UID` and `CEREBRUM_GID` in `.env`.

### It refuses to start: the accounts database

The first start of 1.0 copies the accounts of 0.10 into PostgreSQL, or changes
nothing and says why:

- **"could not be copied"**: 0.10 still works with your accounts, so you can go
  back to it. If the message says that a version before 0.9 was the last to use
  them, update to 0.10, start it once, then update again.
- **"were already copied to a database, and the one in use has none"**: the
  database is new or was lost. [Restore a backup](../running/backups.md#restoring) of it, or check
  `CEREBRUM_DATABASE_URL`. The old file only has the accounts as they were at the
  update, with every token you have revoked since.
- **A warning that the file "was used after its accounts were copied"**: you went back
  to 0.10 and then updated again. Cerebrum goes on with the accounts in the database,
  without what you changed in 0.10. Make those changes again, above all revoked tokens.
- **"`CEREBRUM_AUTH_DB_PATH` names … which isn't there"**: the file wasn't moved,
  or its folder isn't mounted. The message says what to do.

### It refuses to start: the database's password

- **"failed to resolve host 'database'"** after a hand install or upgrade, and
  `docker compose up -d` gives up on the database: its container doesn't run, mostly as
  `CEREBRUM_DATABASE_PASSWORD` isn't in `.env`. `docker compose logs database` says so.
  [Add it](../upgrade/1.0.0.md#upgrade), then run `docker compose up -d` again. Nothing
  is lost.
- **"CEREBRUM_DATABASE_URL is not a PostgreSQL address"** or **"password
  authentication failed"** after a hand install or upgrade: `CEREBRUM_DATABASE_PASSWORD`
  in `.env` is missing, has more than letters and digits in it, or was changed after the
  database was made. Set it, then give it to the database too:

    ```sh
    docker compose up -d database
    docker compose exec database psql -U cerebrum -c '\password'   # asks for it, twice
    docker compose up -d
    ```

- With the install script, run it again: it does all of this.

### It refuses to start in read-only mode

Read-only mode needs the index, and the accounts file of 0.10, outside the vault.
Set `CEREBRUM_INDEX_PATH` and `CEREBRUM_AUTH_DB_PATH` as described in
[Read-only vault](../running/read-only-and-second-instance.md#turn-on-read-only-mode).

### The install script times out waiting for Cerebrum

It prints the backend's last log lines. A first start on a slow machine, or a
large vault being indexed, can take longer than the wait; run the installer
again. If the log shows an error, fix it, then run the installer again: it
keeps your `.env` and notes.

## Signing in

### I lost the invite token for the first account

It's `AUTH_SETUP_TOKEN` in `.env`, and it only works before the first account
exists.

### Locked out of the only admin account

"Too many wrong passwords" says how long to wait; signing in from another
device's address works at once. If the password is lost, another admin can make you a
[link to set a new one](../running/accounts.md#a-new-password-for-someone-else).
Without another admin you can start the accounts over, which keeps every note and its history but removes every account, session and
API token, all access rules and what was set in the app:

```sh
docker compose stop backend
docker compose exec database psql -U cerebrum \
  -c 'TRUNCATE users, startup_backfills CASCADE' \
  -c 'INSERT INTO instance_settings (id) VALUES (1)'
docker compose up -d
```

If this install was once on 0.10, its old accounts are still in `data/auth.sqlite3`
or `vault/.cerebrum/auth.sqlite3`, and Cerebrum won't start without them. Before the
last command, move that file away and make an empty one in its place:

```sh
mv data/auth.sqlite3 data/auth.sqlite3.old
rm -f data/auth.sqlite3-wal data/auth.sqlite3-shm
touch data/auth.sqlite3
```

Then register again with the setup token from `.env`, and invite everyone
again.

### "Too many requests", or everyone has to wait after someone's wrong password

Behind a proxy of your own, Cerebrum sees every request coming from the proxy.
Tell it which address that is; see
[Limits on requests](../running/security.md#limits-on-requests).

### Signing in works, but I'm signed out on every reload

The session cookie isn't being kept. If `AUTH_COOKIE_SECURE=true`, sign in over
`https://`, not `http://`. Behind a reverse proxy, make sure it passes cookies
and the `/api/` path through unchanged.

### Sign-in with my identity provider fails

- **"redirect_uri" errors at the provider:** register the exact return
  address for every address you open Cerebrum on, port included:
  `https://<host>:<port>/api/auth/oidc/callback`.
- **Behind Tailscale serve or a reverse proxy,** provider sign-in doesn't work;
  see
  [Known limits](../running/identity-provider.md#known-limits).
- **An issuer mismatch** shows in the backend log with both values. Copy the
  issuer exactly as the provider shows it, including any trailing `/`.
- **The server can't reach the provider:** the Cerebrum server, not just your
  browser, must reach the issuer address.

## Phone and offline

### The phone doesn't offer to install the app

Phones install only from an address with a certificate they trust. Accepting a
"not secure" warning isn't enough. Use Tailscale or a domain with a real
certificate; see [HTTPS](../running/https.md).

### The app stopped working after I changed the port or address

The installed app belongs to its exact address, port included. Remove it and
install it again from the new address.

### Diagrams don't show offline

Diagrams are drawn by a component that's downloaded the first time you view
one. View a diagram once while online.

## Certificates

### The Tailscale certificate expired

Certificates from `tailscale cert` last 90 days. Fetch a new one and copy it in,
as in
[Tailscale certificate on the built-in HTTPS port](../running/https.md#tailscale-certificate-on-the-built-in-https-port).
`tailscale serve` renews on its own.

### The built-in certificate has the wrong address

The self-signed certificate is made once, at the first start. To make a new
one, see
[Built-in self-signed certificate](../running/https.md#built-in-self-signed-certificate).

## Notes and the index

### Changes made outside Cerebrum don't show up

- Reload the page, or switch back to the window: an open window refreshes its
  note list when it comes back into focus.
- On Docker Desktop for macOS or Windows, file change events don't reach the
  container reliably. Set `WATCHFILES_FORCE_POLLING=1` in `.env` and run
  `docker compose up -d`. If Cerebrum then keeps a processor busy, look less often:
  `WATCHER_POLL_INTERVAL_MS=2000`.
- A full rescan runs every 5 minutes regardless
  (`WATCHER_BACKSTOP_INTERVAL_SECONDS`).
- Files in folders whose name starts with a dot are ignored on purpose.
- A file or folder whose name isn't UTF-8, for example from an old archive, is left
  out: rename it. The log then says "Unable to decode path", and other changes of
  that moment wait for the next rescan. While such a folder is there, Cerebrum polls
  the vault, which takes a little more of the processor.

### New notes aren't found, on a Mac or Windows

With 1.0.0 and 1.0.1 on Docker Desktop, several server processes could damage the search
index, and the log then says "database disk image is malformed". Your notes are not
touched. Upgrade: from 1.0.2 on, one process is used there, and a damaged index is built
again from the notes by itself. The log says so: "the index … is damaged".

### Search or the graph looks wrong

The index is rebuilt from the notes on every start, so a restart fixes a stale
index: `docker compose restart backend`.

### A link or image doesn't work

If its file name contains spaces, see
[Links](../features/links.md#known-limits).

## Desktop app

### It can't find the server

Check that the server answers in a browser on the same computer. The desktop
app needs the address including `http://` or `https://` and the port. To point
it at another address, see
[Connect to a different server](../install/desktop.md#connect-to-a-different-server).
