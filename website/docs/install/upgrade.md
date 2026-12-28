# Upgrade

New releases are listed on the
[releases page](https://github.com/piurizza/cerebrum/releases). Before
upgrading, read the [upgrade notes](../upgrade/index.md) for every release
between yours and the new one: they list anything you need to change.

Your notes are never changed by an upgrade. The search index is rebuilt from
them when Cerebrum starts, so an upgrade can take a moment longer than a normal
restart on a large vault.

## Find your version

The images carry their release number. In the install folder, ask the running
backend:

```sh
docker inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' \
  "$(docker compose ps -q backend)"
```

From 0.9.0, the server says it too, with the commit the image was built from,
to anyone signed in, such as with a
[personal API token](../reference/rest-api.md):

```sh
curl -H "Authorization: Bearer <token>" https://notes.example.com/api/version
```

## Upgrade an install-script install

Run the install command again:

```sh
curl -fsSL https://github.com/piurizza/cerebrum/releases/latest/download/install.sh | sh
```

It replaces `compose.yaml` with the new release's copy, pulls the images and
restarts. Your notes and your settings in `.env` stay as they are.

- If you installed into another folder, put the same
  `CEREBRUM_INSTALL_DIR=...` in front of `sh`.
- If `.env` has a `CEREBRUM_VERSION` line, for example after going back to an
  older release, delete it first. Otherwise Cerebrum stays on that version.

## Upgrade a hand install

In the folder with `docker-compose.yml`:

```sh
git pull
docker compose pull
docker compose up -d
```

`git pull` brings the new release's Compose file. If you set
`CEREBRUM_VERSION` in `.env`, change it to the new version first.

## Go back to an older release

Go back with the older release's own Compose file. A newer one can pass settings in a
form that the older release refuses, and then the backend doesn't start. Your notes,
accounts and `.env` stay. First check the upgrade notes of the release you leave, for
anything to undo.

**An install-script install:** run that release's installer. Delete a
`CEREBRUM_VERSION` line in `.env` first, if there is one.

```sh
curl -fsSL https://github.com/piurizza/cerebrum/releases/download/v0.8.0/install.sh | sh
```

If you installed into another folder, put the same `CEREBRUM_INSTALL_DIR=...` in front of
`sh`: without it, this makes a second, empty server.

**A hand install:** set `CEREBRUM_VERSION=0.8.0` in `.env`, and then:

```sh
git checkout v0.8.0
docker compose pull
docker compose up -d
```

To upgrade again later, run `git checkout main` before the usual steps.

!!! warning "Going back from 1.0 to 0.10"
    0.10 starts with the accounts, settings and note history as they were at the
    upgrade. See [1.0.0](../upgrade/1.0.0.md#go-back).

A release that moved where Cerebrum keeps its state needs that step undone too.

!!! warning "Going back to 0.4.0 or older"
    Releases before 0.5.0 don't know `CEREBRUM_AUTH_DB_PATH` or
    `CEREBRUM_VAULT_READ_ONLY`. If you moved Cerebrum's state out of the
    vault, move `data/auth.sqlite3` (with its `-wal` and `-shm` files) back to
    `vault/.cerebrum/` before going back, or the older release starts with no
    accounts. Don't go back on a read-only instance: an older release would
    write to the vault.

!!! warning "Going back to 0.7.1 or older"
    Back up the accounts database before upgrading to 0.8.0 and restore that
    backup to go back: 0.7.1 can't use an upgraded accounts database. See
    [0.8.0](../upgrade/0.8.0.md).

!!! warning "Going back to 0.6.0 or older"
    Releases before 0.7.0 ignore vault access rules and refuse read-only and
    agent tokens. See [0.7.0](../upgrade/0.7.0.md) for what changes for
    each account.

## Upgrade the apps

- **Phone app and browser:** pick up the new version on their own. When it's
  ready, Cerebrum shows "A new version is available" with a **Reload** button.
- **Desktop app:** install the new release's package; see
  [Desktop app](desktop.md).
