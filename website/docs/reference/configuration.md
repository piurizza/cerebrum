# Configuration

Cerebrum is configured with environment variables. With Docker, set them in
the `.env` file next to the Compose file (`compose.yaml` for the install
script, `docker-compose.yml` for a hand install) and restart with
`docker compose up -d`. Running the backend by
hand, set them in `backend/.env`.

Seven of them can also be changed in the app, with no restart. See
[Settings you can change in the app](#settings-you-can-change-in-the-app).

The **Docker `.env`** column says whether a variable takes effect from
Docker's `.env`. Variables marked *no* are not passed into the container by
`docker-compose.yml`; to change one there, add it under the backend's
`environment:` in a `docker-compose.override.yml`.

This is the one list of every variable.

## Settings you can change in the app

Some variables set a default that can also be changed in **Settings**, by an
admin or a vault's maintainer or owner, with no restart. Their rows below start
with **In the app.**:

| Where in Settings | Variables |
|---|---|
| **Server** tab, **Instance settings (admin)**, for admins | `CEREBRUM_ACTIVITY_LOG`, `CEREBRUM_ACTIVITY_RETENTION_DAYS`, `CEREBRUM_TIMEZONE`, `CEREBRUM_TOKEN_MAX_DAYS` |
| **Preferences** tab, **Vault preferences**, one block per vault | `CEREBRUM_DAILY_NOTE_FOLDER`, `CEREBRUM_TEMPLATES_FOLDER`, `CEREBRUM_LINK_FORMAT`, `CEREBRUM_HOME_NOTE`, `CEREBRUM_DAILY_HEADING` |

`CEREBRUM_MAIN_VAULT_ACCESS` is not on these tabs. It is the main vault's
default access, which the main vault's **Access** panel shows and changes, and
it follows the same rule below.

**A variable wins.** For each field, the first of these that applies is used:

1. **The environment.** A variable that is set and not blank. The field is
   then locked in the app and reads "Set on the server by `VARIABLE`."
2. **A value saved in the app.**
3. **The main vault's variable,** for a vault other than the main vault. The
   field reads "Follows the main vault's server setting." Only the main
   vault's *variable* is followed, never a value saved in its own
   preferences, so changing the main vault's preferences never changes
   another vault. The home note is never followed.
4. **The built-in default.**

A blank variable counts as unset: `CEREBRUM_LINK_FORMAT=` locks nothing.

A value saved in the app under a locked field is kept, and the field shows
"Your saved value (...) applies if `VARIABLE` is removed." with a **Clear**
button. Remove the line from `.env`, run `docker compose up -d`, and the saved
value applies. The same holds for `CEREBRUM_MAIN_VAULT_ACCESS`, which locks the
main vault's default access in both **Access** panels.

A key in a vault's `CEREBRUM_VAULTS` entry (`daily_note_folder`,
`templates_folder`, `link_format`, `home_note`, `daily_heading`) locks that field for that vault
only, and shows as set by `CEREBRUM_VAULTS`. Remove the key to edit the field
in the app.

Everything else stays in `.env`: paths and mounts, ports, bind address and
TLS, sign-in and OIDC, the limits on requests, CORS, `CEREBRUM_ALLOW_REMOTE_IMAGES`,
`CEREBRUM_VAULT_READ_ONLY` and the embeddings settings.

In the app, a retention of `0` means keep every entry. The variable still
rejects `0`: leave it blank to keep everything.

Changes apply at once and need no restart.

## Vault and notes

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `CEREBRUM_VAULT_PATH` | `./vault` (`/data/vault` in Docker) | no | Folder of `.md` notes, as the backend sees it. In Docker this is the mounted `/data/vault`; you set the host folder with `CEREBRUM_VAULT_HOST_PATH` instead. |
| `CEREBRUM_VAULT_HOST_PATH` | `./vault` | yes | Host folder mounted into the container as the vault. |
| `CEREBRUM_VAULT_READ_ONLY` | `false` | yes | `true` serves the vault without ever writing to it. See [Read-only vault](../running/read-only-and-second-instance.md). |
| `CEREBRUM_VAULT_NAME` | `default` | yes | The main vault's name, shown in the vault switcher: lowercase letters, digits, `-` and `_`, starting with a letter or digit, at most 64 characters. Blank means `default`. See [Several vaults](../running/several-vaults.md). |
| `CEREBRUM_VAULTS` | *(unset)* | yes | Extra vaults served next to the main one, as a JSON list such as `[{"name": "work", "path": "/data/vaults/work"}]`. Each needs a `name` (same rule as `CEREBRUM_VAULT_NAME`, unique) and a `path` (in Docker, a mounted folder inside the container). Optional keys: `read_only`, `index_path` (default `<path>/.cerebrum/index.sqlite3`; required for a read-only vault), `daily_note_folder`, `templates_folder`, `link_format`, `home_note` and `history` (`true` or `false`; default: `CEREBRUM_HISTORY`). A key here, other than `history`, locks that field for that vault in the app. An omitted `daily_note_folder`, `templates_folder` or `link_format` follows the main vault's variable, unless a value is saved for the vault in the app; `home_note` is never followed. Folders must not overlap and indexes must not be shared, or Cerebrum refuses to start. Admins can use every extra vault; other accounts need an access rule, set in **Settings** (see [Vault access and agents](../running/agents-and-access.md)). Unset means no extra vaults. See [Several vaults](../running/several-vaults.md). |
| `CEREBRUM_DAILY_NOTE_FOLDER` | `daily` | yes | **In the app.** Vault folder the **Today** button creates daily notes in. Set here, it locks the main vault's field in the app, and other vaults follow it unless they have their own. Preferences, per vault. |
| `CEREBRUM_TEMPLATES_FOLDER` | `templates` | yes | **In the app.** Vault folder that holds note templates. Locks and is followed like the daily note folder. Preferences, per vault. |
| `CEREBRUM_LINK_FORMAT` | `markdown` | yes | **In the app.** `markdown` or `wikilink`: the link form the editor inserts and agents are asked to write. Both forms are always read. Locks and is followed like the daily note folder. Preferences, per vault. |
| `CEREBRUM_HOME_NOTE` | *(unset)* | yes | **In the app.** A vault-relative note, such as `index.md` (`.md` is added if missing), that the web app opens when you open the main vault, instead of the tag browser. The tag browser stays at `/tags`, with a **Tags** link in the sidebar. If the note does not exist, the tag browser is shown. Locks the main vault's field only; other vaults never follow it. Preferences, per vault. |
| `CEREBRUM_DAILY_HEADING` | *(unset)* | yes | **In the app.** How a new daily note writes the date in its heading, as a [date format](../features/notes-and-templates.md#date-formats) such as `YYYY-MM-DD`. Unset means the full date. Locks and is followed like the daily note folder. Preferences, per vault. |
| `CEREBRUM_TIMEZONE` | *(unset)* | yes | **In the app.** IANA time zone, such as `Europe/Rome`, whose today the MCP task tools use when an agent gives no date. Unset means the server's zone, which is UTC in Docker. The web app uses the device's date. **Server** tab. |
| `VITE_DAILY_NOTE_FOLDER` | *(unset)* | yes | Older name for `CEREBRUM_DAILY_NOTE_FOLDER`, still read as a fallback, and locks the field the same way. |
| `VITE_TEMPLATES_FOLDER` | *(unset)* | yes | Older name for `CEREBRUM_TEMPLATES_FOLDER`, still read as a fallback, and locks the field the same way. |
| `MAX_ATTACHMENT_SIZE_BYTES` | `10000000` | yes | Largest file, in bytes, that can be attached to a note, and, with 1 MiB more, the largest note the API takes. In Docker, the bundled web server follows it. |

## State outside the vault

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `CEREBRUM_INDEX_PATH` | `<vault>/.cerebrum/index.sqlite3` | yes | Where the search and link index lives. A large vault also gets a folder beside it, with `-words` after its name. Blank means the default. Use a disk of this machine, not a network folder. Required outside the vault for a read-only vault. |
| `CEREBRUM_AUTH_DB_PATH` | `<vault>/.cerebrum/auth.sqlite3` | yes | Where 0.10 kept the accounts. They are now in PostgreSQL: the first start copies them from this file and leaves it as it is. |
| `CEREBRUM_DATABASE_PASSWORD` | none | yes | The password of the PostgreSQL database that Compose runs beside Cerebrum. Letters and digits only. The install script makes one up. It is read when the database is made, so changing it later needs the same change in the database. |
| `CEREBRUM_DATABASE_URL` | the one Compose runs | yes | Required outside Compose. The PostgreSQL database (16 or newer, with UTF-8 text) with the accounts and settings. Set it to use a server of your own, and Compose starts none, as `postgresql://user:password@host:5432/name`. In the password, write characters such as `@`, `:`, `/` and `%` percent-encoded (`@` is `%40`). In `.env`, put it in single quotes if it has a `$`. PgBouncer works in session mode only. |
| `CEREBRUM_DATA_HOST_PATH` | `./data` | yes | Host folder for the optional `/data/cerebrum` mount that holds the two files above when they live outside the vault. |

## Accounts and sign-in

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `AUTH_JWT_SECRET` | *(required)* | yes | Secret that signs session tokens. At least 32 characters; the install script generates one. |
| `AUTH_SETUP_TOKEN` | *(required)* | yes | One-time invite token for the first account, which becomes the admin. |
| `AUTH_ACCESS_TOKEN_TTL_MINUTES` | `10` | yes | How long an access token lasts, in minutes. |
| `AUTH_REFRESH_TOKEN_TTL_DAYS` | `30` | yes | How long a session lasts without signing in again, in days. |
| `AUTH_COOKIE_SECURE` | *(unset)* | yes | Whether the session cookie is sent over HTTPS only. Unset, it is for a browser that comes in over HTTPS. `true`: always, and signing in over plain HTTP stops working. `false`: never. |
| `CEREBRUM_MAIN_VAULT_ACCESS` | `write` | yes | **In the app.** What a person gets on the main vault when no access rule names them: `write`, `read` or `none`. Admins can use the vault whatever this says, unless `CEREBRUM_ADMINS_USE_EVERY_VAULT` is `false`. A rule on an account overrides this. An agent account gets nothing without a rule. Other vaults give nothing without a rule. Blank means the default an owner saved in the app, else `write`. When set, it wins over the saved default and locks it in the **Access** panels. See [Vault access and agents](../running/agents-and-access.md). |
| `CEREBRUM_ADMINS_USE_EVERY_VAULT` | `true` | yes | `false` means that an admin reads a vault only with a rule, or with logged emergency access. See [Admins who need a rule](../running/agents-and-access.md#admins-who-need-a-rule). |
| `CEREBRUM_ACTIVITY_LOG` | `false` | yes | **In the app.** `true` records every note change (create, edit, move, delete, attachment upload, task change) and every admin action in the accounts database, with the account, token, channel (web, API or MCP), vault, path and time. Off by default. Changes to settings are recorded even when it is off. **Server** tab. |
| `CEREBRUM_ACTIVITY_RETENTION_DAYS` | *(unset)* | yes | **In the app.** Days an activity entry is kept; older ones are deleted once a day, and at startup. Blank keeps every entry, and is the only way to keep everything from the variable (`0` is refused). Applies whether or not the log is on. **Server** tab, where `0` means keep forever. |
| `CEREBRUM_TOKEN_MAX_DAYS` | `0` | yes | **In the app.** The most days a new [API token](../running/agents-and-access.md#tokens-that-end-or-are-for-some-vaults) may last; `0` or blank sets no limit. Tokens made before keep the end they have, or none. **Server** tab. |
| `CEREBRUM_TRASH_RETENTION_DAYS` | `30` | yes | Days a [deleted note](../features/notes-and-templates.md#deleting-a-note) stays in the vault's `.trash/` before it is removed for good, at startup and then once a day. `0` deletes notes for good at once and leaves what is in the trash. |
| `CEREBRUM_HISTORY` | `false` | yes | `true` keeps [every version of every note](../running/note-history.md), with the account that saved it, in the database. A vault's own `history` key in `CEREBRUM_VAULTS` wins over it. A read-only vault never has a history. |
| `CEREBRUM_HISTORY_RETENTION_DAYS` | `365` | yes | Days a replaced version stays in the history. `0` keeps every version. |
| `CEREBRUM_PROCESSES` | *(unset)* | yes | How many processes answer requests, 1 to 32. More let more agents search at once; each takes about 170 MB of memory. Unset means one for each core and GB of memory, 4 at most. Always one when a search index is in a folder that Docker Desktop shares with the container, in a network folder, or on another disk that several could damage it on; the log says so. Only on Linux, Docker included; elsewhere there is always one. Each opens up to 10 connections to PostgreSQL, 80 together. |
| `CEREBRUM_VAULTS_DIR` | *(unset)* | yes | A folder where admins can create vaults from the app: a vault named `support` is the folder `support` inside it, and an existing folder of that name is adopted. In Docker this is a folder inside the container, so mount a host folder there, or created vaults vanish with the container (Settings warns when it is not mounted). The folder must not be inside, or contain, the main vault, an extra vault, an index or the accounts database, or Cerebrum refuses to start. Unset means vaults can't be created in the app. |
| `AUTH_PASSWORD_LOGIN` | `true` | yes | `false` turns off password registration, and password sign-in for non-admins who have linked a provider. Admins always keep their password. Needs a provider configured. |
| `OIDC_ISSUER` | *(unset)* | yes | Issuer URL of an OpenID Connect provider. Set it with `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET` to turn on sign-in with the provider. |
| `OIDC_CLIENT_ID` | *(unset)* | yes | Client ID registered at the provider. |
| `OIDC_CLIENT_SECRET` | *(unset)* | yes | Client secret registered at the provider. |
| `OIDC_PROVIDER_NAME` | `SSO` | yes | Name on the sign-in button: "Sign in with *name*". |
| `OIDC_SCOPES` | `openid profile email` | yes | Scopes requested from the provider; `openid` is always added. |
| `OIDC_ADMIN_GROUP` | *(unset)* | yes | Provider group whose members are admins, updated at each provider sign-in. |
| `OIDC_GROUPS_CLAIM` | `groups` | yes | Token claim that lists the user's groups. |
| `OIDC_GROUP_ACCESS_DAYS` | `30` | yes | Days that [a group's access to a vault](../running/identity-provider.md#vaults-for-a-group) lasts after a provider sign-in, which renews it. |
| `OIDC_ALLOW_INSECURE_ISSUER` | `false` | yes | Accepts an `http://` issuer on any host. For test setups only. |

## Network and ports

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `CEREBRUM_PORT` | `7811` | yes | Host port for the web app over HTTP. |
| `CEREBRUM_HTTPS_PORT` | `7812` | yes | Host port for the web app over HTTPS, with a self-signed certificate. |
| `CEREBRUM_BIND_ADDRESS` | `127.0.0.1` | yes | Network interface both ports listen on. The default is this machine only; `0.0.0.0` makes Cerebrum reachable by every device on your network, over plain HTTP too. |
| `CEREBRUM_TLS_SAN` | *(unset)* | yes | Extra names for the self-signed certificate, comma-separated, for example `IP:192.0.2.10,DNS:notes.example.lan`. |
| `CEREBRUM_BACKEND_ADDRESS` | `backend:8000` | yes | Where the frontend container forwards `/api/`, as `host:port`. Only for a setup of your own where the backend has another name. DNS search domains are not applied: in a cluster, give the fully qualified name, or every API call answers 502. |
| `CEREBRUM_ALLOW_REMOTE_IMAGES` | `false` | yes | Shows images from other sites in notes. Off, the page's security policy blocks them, so a note can't send what it contains to another server by being opened. |
| `CEREBRUM_SIGN_IN_LIMIT` | `300` | yes | The most sign-in requests from one address in a minute; `0` for no limit. See [Limits on requests](../running/security.md#limits-on-requests). |
| `CEREBRUM_API_LIMIT` | `500` | yes | The most other requests of one token or session in a second; `0` for no limit. |
| `CEREBRUM_TRUSTED_PROXIES` | *(unset)* | yes | Addresses or networks of a proxy of your own in front of Cerebrum, comma-separated. Its `X-Forwarded-For` header then says whose request it is, for the limits. |
| `CEREBRUM_HSTS` | `false` | yes | Tells browsers to use only HTTPS for this address, for a year. Only with a certificate they trust; see [HTTPS only](../running/https.md#https-only). |
| `CORS_ORIGINS` | *(unset)* | no | Web origins allowed to call the API from a browser on another origin. Unset, none in production (`APP_ENV=production`, as in Docker) and the Vite dev server otherwise. |
| `CEREBRUM_METRICS` | `false` | yes | Serves `/metrics` on the backend container, without a sign-in, for Prometheus. The web server doesn't forward it. See [Watching the server](../running/monitoring.md). |
| `MCP_ENABLED` | `true` | yes | Serves the MCP endpoint for agents at `/api/mcp`. |

## Index and file watching

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `WATCHER_ENABLED` | `true` | yes | Watches the vault for changes made outside Cerebrum and keeps the index current. |
| `WATCHER_DEBOUNCE_MS` | `400` | yes | How long, in milliseconds, to collect file changes before indexing them. |
| `WATCHER_BACKSTOP_INTERVAL_SECONDS` | `300` | yes | How often, in seconds, a full rescan catches anything the watcher missed. |
| `WATCHER_RENAME_PAIRING_WINDOW_SECONDS` | `30` | yes | How long, in seconds, a deleted note is remembered so a later re-creation counts as a rename. |
| `WATCHFILES_FORCE_POLLING` | *(unset)* | yes | Polls the vault instead of using file system events. Turn on for Docker Desktop on macOS or Windows, and for network file systems. |
| `WATCHER_POLL_INTERVAL_MS` | `300` | yes | With `WATCHFILES_FORCE_POLLING`, how often, in milliseconds, to look for changes. Raise it when Cerebrum keeps a processor busy with a big vault. |

## Search by meaning

Search by meaning finds notes whose words differ from the query's. It needs an
embeddings service, and is off until you point Cerebrum at one: with no address
set, search is keyword-only and nothing is sent anywhere. If the service stops
answering, search falls back to keywords until it returns.

The bundled embedder reads about 25 notes a second on a 16-core desktop, so
the first pass over 10,000 notes takes several minutes, in the background; a
smaller machine takes longer. After that only saved notes are read again.

To add the bundled embedder to an install that already exists, put
`COMPOSE_PROFILES=semantic` and `CEREBRUM_EMBEDDINGS_URL=http://embedder:8000`
in `.env` and run `docker compose up -d`.

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `CEREBRUM_SEMANTIC_SEARCH` | *(unset)* | no | Install script only: `1` on a first install starts Cerebrum's own embedder container (the `semantic` Compose profile) and sets `CEREBRUM_EMBEDDINGS_URL` to it. It runs a small multilingual model on the CPU and needs about 1 GB of free memory. |
| `COMPOSE_PROFILES` | *(unset)* | no | Read by Docker Compose itself from `.env`, not passed to Cerebrum: `semantic` starts the bundled embedder container on every `docker compose up`. The install script writes it for `CEREBRUM_SEMANTIC_SEARCH=1`; set it in `.env`, not with a one-off `--profile` flag, or the next plain `up -d` stops the embedder. With a profile of your own in an override file, end the list with a comma, such as `mine,`: without it Compose leaves out the database. |
| `CEREBRUM_EMBEDDINGS_URL` | *(unset)* | yes | Address of an OpenAI-compatible embeddings service, such as `http://embedder:8000` for the bundled one, or Ollama or vLLM. Cerebrum posts to `<address>/v1/embeddings`. Unset means search by meaning is off. |
| `CEREBRUM_EMBEDDINGS_MODEL` | `intfloat/multilingual-e5-small` | yes | Model name sent with each request. Changing it re-embeds every note. |
| `CEREBRUM_EMBEDDINGS_API_KEY` | *(unset)* | yes | Sent as `Authorization: Bearer <key>` when the service wants one. |
| `CEREBRUM_EMBEDDINGS_QUERY_PREFIX` | `query: ` | yes | Text put before a search query. E5 models need these two prefixes; for a model without them, set both to empty. |
| `CEREBRUM_EMBEDDINGS_PASSAGE_PREFIX` | `passage: ` | yes | Text put before a note's text. |
| `CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS` | `20.0` | yes | How long one request to embed notes may take. A search waits at most 3 seconds for its query, or this long if shorter, then answers by keyword. |
| `CEREBRUM_MCP_SEARCH_BY_MEANING` | `true` | yes | `false` keeps the MCP `search-notes` tool keyword-only, unless the agent passes a `mode`, while the web app and `/api/search` still match by meaning. On recall tests, agents searching for themselves found less with meaning on, and a hook that searched `/api/search` for them found more. Has no effect while `CEREBRUM_EMBEDDINGS_URL` is unset. |
| `CEREBRUM_EMBEDDER_THREADS` | half the cores | yes | Threads the bundled embedder uses for one embedding. Lower it to leave more of the machine to everything else. |

## Install and containers

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `CEREBRUM_VERSION` | `latest` | yes | Image tag Compose runs. The install script pins it to the installed release. |
| `CEREBRUM_UID` | `1000` | yes | User ID the backend runs as, so files it writes in the vault belong to you. |
| `CEREBRUM_GID` | `1000` | yes | Group ID the backend runs as. |
| `CEREBRUM_INSTALL_DIR` | `~/cerebrum-server` | no | Install script only: the folder it installs into. |

## Application

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `APP_ENV` | `development` (`production` in Docker) | no | Not used yet: the backend does not read it. |
| `APP_NAME` | `Cerebrum` | no | The name the server reports in its health check and to MCP clients. |
| `LOG_LEVEL` | `INFO` | yes | How much the backend logs: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` (case is ignored). Anything else fails startup. |

## Build-time (developers)

These are read when the web or desktop app is built, not at runtime.

| Variable | Default | Docker `.env` | What it does |
|---|---|---|---|
| `VITE_API_BASE_URL` | *(unset)* | no | API address for a web build that is not served behind the bundled proxy. |
| `VITE_DEFAULT_SERVER_URL` | `http://localhost:7811` | no | Server the desktop app connects to on first launch. Users can change it in the app. |
