# Several vaults

One Cerebrum can serve several vaults behind one login. You keep one server,
one address and one phone-app install, and switch between vaults in the
sidebar.

Each vault is an island. It has its own index, search, graph, backlinks and
task list, and a link never reaches into another vault. Nothing is shared
between vaults except the accounts.

!!! warning "Who can use which vault"
    **Admins** can use every vault. Every other account can read and write
    the **main vault**, and an **extra vault** doesn't exist for it until an
    admin gives it access. Change either per account in **Settings**; see
    [Vault access and agents](agents-and-access.md).

    Accounts made admin through your identity provider's admin group
    (`OIDC_ADMIN_GROUP`) count as admins, and an assistant connected with an
    admin's token can reach every vault.

    If you invite other people, keep the notes meant to stay private in an
    extra vault, not in the main one.

## The example

This page follows one setup: you run Cerebrum on your own, and want three
vaults.

| Vault | What it holds | Folder on the server |
|---|---|---|
| `personal` | Your own notes. The main vault, the one you have today. | `vault/` in the install folder |
| `work` | Work notes, kept apart from the personal ones. | `work-notes/` in the install folder |
| `archive` | Old notes another tool keeps, which Cerebrum must never change. | `/srv/old-notes` |

## Set it up

In the install folder (`~/cerebrum-server` for the install script):

1. Create the new folders as yourself, so Cerebrum can write to them:

    ```sh
    mkdir -p work-notes data
    ```

    `data/` holds the archive's search index. A read-only vault can't keep
    its index inside its own folder.

2. Mount the folders in an override file next to the Compose file, so updates
   don't overwrite it: `compose.override.yaml` for an install-script install,
   `docker-compose.override.yml` for a hand install. Each extra vault goes
   under `/data/vaults/<name>`:

    ```yaml
    services:
      backend:
        volumes:
          - ./work-notes:/data/vaults/work
          - /srv/old-notes:/data/vaults/archive:ro
          - ./data:/data/cerebrum
    ```

    The `:ro` mounts the archive read-only, so even a bug can't change it.
    If the file already mounts `./data`, keep that line once.

3. In `.env`, name the main vault and list the extra ones. `CEREBRUM_VAULTS`
   is a JSON list, on one line:

    ```sh
    CEREBRUM_VAULT_NAME=personal
    CEREBRUM_VAULTS=[{"name": "work", "path": "/data/vaults/work"}, {"name": "archive", "path": "/data/vaults/archive", "read_only": true, "index_path": "/data/cerebrum/archive-index.sqlite3"}]
    ```

    The paths are folders inside the container, as mounted in step 2.

4. Apply it with `docker compose up -d`.

!!! warning "Mount every extra vault"
    Cerebrum never creates an extra vault's folder. If one isn't mounted, that
    vault shows empty and refuses every write until it is; see
    [When a vault folder is missing](#when-a-vault-folder-is-missing).

Each entry in `CEREBRUM_VAULTS` takes these keys:

| Key | Needed | What it does |
|---|---|---|
| `name` | yes | Lowercase letters, digits, `-` and `_`, starting with a letter or digit, at most 64 characters. It shows in the switcher and in addresses. |
| `path` | yes | The vault's folder, inside the container. |
| `read_only` | no | `true` serves the vault without ever writing to it. See [Read-only vault](read-only-and-second-instance.md). |
| `index_path` | no | Where the vault's search index lives. Default: `<path>/.cerebrum/index.sqlite3`. A read-only vault must set it, to a file outside its folder. It can't be inside another vault's folder. |
| `daily_note_folder` | no | Default: the main vault's `CEREBRUM_DAILY_NOTE_FOLDER`. Set here, it can't be changed in the app. |
| `templates_folder` | no | Default: the main vault's `CEREBRUM_TEMPLATES_FOLDER`. Set here, it can't be changed in the app. |
| `link_format` | no | `markdown` or `wikilink`. Default: the main vault's `CEREBRUM_LINK_FORMAT`. Set here, it can't be changed in the app. |
| `home_note` | no | A note in this vault the web app opens instead of the tag browser, such as `index.md`. Not inherited: default is none. Set here, it can't be changed in the app. |
| `daily_heading` | no | How a new daily note writes its date. Default: the main vault's `CEREBRUM_DAILY_HEADING`. Set here, it can't be changed in the app. |
| `history` | no | `true` or `false`: whether [every version of its notes](note-history.md) is kept. Default: `CEREBRUM_HISTORY`. |

A key you leave out can be changed in the app: a vault's maintainers and owners
set it on the **Preferences** tab, and it overrides the main vault's variable
for that vault. See [Change settings in the app](settings-in-the-app.md).

The main vault keeps its own settings: `CEREBRUM_VAULT_PATH`,
`CEREBRUM_INDEX_PATH`, `CEREBRUM_VAULT_READ_ONLY` and the others in the
[configuration reference](../reference/configuration.md).

Adding or removing a vault in `CEREBRUM_VAULTS` needs a restart: change
`.env` and run `docker compose up -d` again. To add vaults without a restart,
see [Create vaults in the app](#create-vaults-in-the-app).

A vault's access rules and default follow the vault, which Cerebrum recognises
by its name together with the folder it last served. A vault taken out and
listed again with the same `path` gets its rules back. A name given to a
different folder after it was out of the list starts with no rules; see
[Vault access and agents](agents-and-access.md#vault-access-in-settings).

## Create vaults in the app

An admin can create a vault by name in **Settings**, under **Vaults (admin)**,
with no restart and no `.env` change. This needs one setting: a base folder
where the vaults live.

Vaults made this way are **app vaults**. Vaults listed in `CEREBRUM_VAULTS`
(and the main vault) are **env vaults**: they work as described above and
are added, changed and removed only in `.env`. An app vault is always
writable and uses the main vault's link style, daily note folder and templates
folder until a maintainer or owner changes them on the **Preferences** tab.
**Settings** marks
each vault as set in the environment or created in the app, and offers
**Remove** only for the second kind.

### Set the base folder

1. Create the folder on the host as yourself, so Cerebrum can write to it:

    ```sh
    mkdir -p vaults
    ```

2. Mount it in the override file (see [Set it up](#set-it-up)), at the path
   you give in step 3:

    ```yaml
    services:
      backend:
        volumes:
          - ./vaults:/data/vaults
    ```

3. In `.env`, point `CEREBRUM_VAULTS_DIR` at that path inside the container:

    ```sh
    CEREBRUM_VAULTS_DIR=/data/vaults
    ```

4. Apply it with `docker compose up -d`.

The base folder must be its own folder. Cerebrum refuses to start when it is
inside, or contains, the main vault, an extra vault, an index or the accounts
database. A vault's folder inside it is `<base>/<name>`, so don't also list
one of those in `CEREBRUM_VAULTS`.

!!! warning "Mount the base folder"
    The base folder is inside the container. If you don't mount a host folder
    there, the vaults you create vanish when the container is recreated, for
    example by an update. **Vaults (admin)** warns when the folder isn't
    mounted. Mount it before you create the first vault.

### Create a vault

In **Settings**, under **Vaults (admin)**, enter a name and choose
**Create vault**. The name follows the same rule as for
[`CEREBRUM_VAULTS`](#set-it-up): lowercase letters, digits, `-` and `_`.
The vault's folder is `<base>/<name>`, such as `/data/vaults/support`, and
`vaults/support` on the host in the example above.

For scripts, `POST /api/vaults` with `{"name": "support"}` does the same.

If the folder is already there, Cerebrum adopts it and keeps what is in it. To
bring in existing notes, put the folder in the base folder first, then create
a vault of that name. Cerebrum refuses a name whose folder is a link, or is
inside or contains another vault's folder.

### Indexing

A new vault shows **Indexing** until its search index is built. A vault with
many notes can take a while. Meanwhile:

- The vault is listed, and you can open it. It shows what is indexed so far.
- Writes are accepted. A note you save while it indexes is kept.
- An [assistant](../agents/mcp-tools.md) that searches or lists in it gets a
  message to try again shortly. Reading one note by its path works.

The vault shows as ready when the index is done.

### Who can use it

A new vault is visible only to admins. Everyone else gets nothing there until
an admin adds an access rule under **Vault access (admin)**. For an assistant,
make an [agent account](agents-and-access.md#agents) with its rule. See
[Vault access and agents](agents-and-access.md).

### Remove and restore

An admin removes an app vault with **Remove** in **Vaults (admin)**
(`DELETE /api/vaults/{name}`). Removal:

- ends access at once, for people and for assistants. The vault is gone from
  the switcher, and its address answers "Vault not found".
- keeps the folder and every note in it, and the search index in its `.cerebrum`
  folder.
- keeps the vault's access rules. They give nothing while the vault is
  removed.
- keeps the name taken. You can't create a new vault with that name, because
  devices and assistants still hold copies and settings under it. Creating it
  again is refused with a hint to restore it.

Removed vaults are listed under **Removed**, with **Restore**
(`POST /api/vaults/{name}/restore`, and `GET /api/vaults/removed` lists them).
Restoring brings back the folder, the notes and the access the vault had, and
looks for notes that changed in the meantime. If someone deleted the folder in the
meantime, the vault comes back without notes.

To get rid of the notes, delete the folder yourself on the host. Their texts are also
in the [note history](note-history.md), which is in the database: a restored vault still
has it, for everybody who may write there. To get rid of that too,
[delete the vault's history](note-history.md#deleting-a-history). A removed vault's name
stays taken.

### Back up app vaults

An app vault is a plain folder in the base folder. Back up the base folder
as you back up any vault folder; see [Backups](backups.md). The access rules,
and which vaults exist, are in the database, which the backup command copies too.
Restoring only needs the folder that removal keeps.

## What you see

- **A vault switcher** in the sidebar, under the page links, and in the menu
  on a phone. It appears only when your account can see more than one vault.
  A read-only vault shows as `archive (read-only)`.
- **The vault's name** in the top bar and the browser tab.
- **Addresses per vault.** The main vault keeps today's addresses, so old
  links and bookmarks still work. Every other vault has the same pages under
  `/v/<name>/`:

    | Page | `personal` (main) | `work` |
    |---|---|---|
    | Front page | `/` | `/v/work/` |
    | A note | `/notes/ideas.md` | `/v/work/notes/ideas.md` |
    | Graph | `/graph` | `/v/work/graph` |
    | Tasks | `/tasks` | `/v/work/tasks` |
    | Review | `/review` | `/v/work/review` |

    An account that can't use a vault gets "Vault not found" at its address,
    the same as for a vault that doesn't exist.

- **Each vault's own settings.** **Today**, templates, the home note and the
  `[[` picker follow the vault you are in. In `archive`, the "This vault is read-only"
  banner shows and the write controls are hidden.

Switching vaults while a note has unsaved changes asks first, as leaving the
note any other way does.

## Offline

Every vault you can see is kept [offline](../features/offline.md) on your
device, and each one remembers when it was last copied. When a vault is
removed, or you can no longer see it, its offline copy is deleted the next
time Cerebrum syncs with a connection.

## AI assistants

Every [MCP tool](../agents/mcp-tools.md) takes an optional `vault` argument
with a vault's name. Without it, a tool uses the main vault, as before. The
`list-vaults` tool tells the assistant which vaults it can use. It appears
only when the server has more than one vault, or when `CEREBRUM_VAULTS_DIR`
is set, because a vault can then appear at any time.

You don't need a new connection per vault: one connection to the server
reaches every vault the token's account can use. Writes to a read-only vault
are refused. To keep an assistant to some vaults, give it an
[agent account](agents-and-access.md#agents) with access to those only.

For scripts, the [REST API](../reference/rest-api.md) serves each vault under
`/api/v/<name>/`, and `GET /api/vaults` lists the ones you can use.
`GET /api/search-vaults` [searches several](../reference/rest-api.md#search) in
one call.

## When Cerebrum refuses to start

Cerebrum checks the vaults when it starts, and stops with an error that names
the vault when something is wrong. See it with `docker compose logs backend`.
The host folders you mount must not nest either: Cerebrum stops when one
vault's folder turns out to be inside another's on disk.

| Problem | Fix |
|---|---|
| A name breaks the rule above, or two vaults share one. The main vault counts, under `CEREBRUM_VAULT_NAME`. | Pick another name. |
| Two vault folders are the same, or one is inside another, such as `/data/vault/work`. | Mount each vault in its own folder, under `/data/vaults/<name>`. |
| Two vaults are the same folder, or one is inside another, on the host, such as mounts of `~/notes` and `~/notes/work`. | Mount each vault from a host folder of its own. |
| Two vaults use the same `index_path`, or an index is the accounts file of 0.10. | Give each vault its own index file. |
| An extra vault's `index_path`, or the main vault's `CEREBRUM_INDEX_PATH`, is inside another vault's folder. | Put the index in the vault's own folder (the default) or outside every vault, such as in `/data/cerebrum`. |
| A read-only vault would hold its own index, another vault's index or the accounts file of 0.10. | Set `index_path` to a file outside the vault, as for `archive` above. |
| `CEREBRUM_VAULTS` isn't valid JSON, or an entry has an unknown key such as `readonly`. | Fix the line in `.env`. |

## When a vault folder is missing

Cerebrum creates the main vault's folder when it is missing and writable, as
before: at startup, and again when a write finds it gone. It never creates an
extra vault's folder, writable or not: it starts anyway, shows that vault
empty, refuses every write to it (the REST API answers 503, an assistant gets
an error) and logs a warning naming it. `GET /api/vaults` and `list-vaults`
show it with `ok: false`. A file where the folder should be counts as
missing.

While any vault's folder is missing, the
[health check](../reference/rest-api.md) answers `degraded` instead of `ok`.
It answers with a 503 only when the main vault's folder is missing, so one
missing extra vault doesn't stop the web app or the desktop app from
connecting. It doesn't say which vault; the log does.

Once the folder is back, Cerebrum notices within a few seconds, reads its notes
and watches it for changes again. No restart is needed.

## When an extra vault can't start

If an extra vault's search index can't be opened or built when Cerebrum
starts, for example because its `index_path` folder isn't writable or the
file is damaged, Cerebrum starts anyway and logs an error naming the vault.
That vault shows empty, refuses every write (with a message saying it failed
to start and pointing to the log, not the missing-folder one) and is listed
with `ok: false` until you fix the cause and restart Cerebrum; the health
check answers
`degraded`. An index is rebuilt from the notes, so deleting a damaged one is
safe. The same problem with the main vault's index still stops Cerebrum.

## Backups

Back up every vault's folder, as you back up the main one; see
[Backups](backups.md). An index is rebuilt from the notes, so you can skip
it.

## Coming from a second instance

If you ran a second Cerebrum for separate notes, you can fold it into the
main one:

1. Stop the second instance with `docker compose down` in its install folder.
2. Mount its notes folder as an extra vault, as in
   [Set it up](#set-it-up), for example
   `/home/<you>/cerebrum-work/vault:/data/vaults/work`, and add it to
   `CEREBRUM_VAULTS`. Start the main instance.
3. Point your assistant connections at the main server, with a token from an
   account that can use the vault, such as an
   [agent account](agents-and-access.md#agents) made for it, and have them
   pass `vault` with the vault's name.
4. Remove the old containers with their database, which can't be undone:
   `docker compose down --volumes` in its install folder. Remove its phone-app install
   too.

People you invited to the second instance have no account on the main one.
Invite them there, then give them the vault under **Vault access (admin)**.

A read-only second instance over the main vault's own folder isn't needed
any more either: give those accounts **Read** on the main vault, or set
`CEREBRUM_MAIN_VAULT_ACCESS=read`; see
[Vault access and agents](agents-and-access.md).
