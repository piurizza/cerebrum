# Security

This page describes what Cerebrum's security-related settings do, so you can
choose a setup that fits your network. Whether a setup is safe enough depends
on your network and on who can reach the server.

## Who can reach Cerebrum

| Setting | Effect |
|---|---|
| `CEREBRUM_BIND_ADDRESS=127.0.0.1` (default) | Both ports answer only on the server itself. Other devices need something in between, such as [Tailscale serve](https.md#tailscale-serve) or a reverse proxy. |
| `CEREBRUM_BIND_ADDRESS=0.0.0.0` | Both ports answer on every network the server is connected to. Anyone on those networks sees the sign-in page and the MCP endpoint. A host firewall such as ufw doesn't block ports Docker publishes; to narrow access, bind to one address instead. |
| `CEREBRUM_BIND_ADDRESS=<one address>` | The ports answer only on that address, for example the server's tailnet address. |
| A reverse proxy reachable from the internet | Cerebrum is on the internet too: its sign-in page, registration and MCP endpoint. Name the proxy in `CEREBRUM_TRUSTED_PROXIES`, or a stranger's wrong passwords and requests make everyone wait; see [Limits on requests](#limits-on-requests). |

Plain HTTP on port 7811 sends passwords and API tokens unencrypted. Use HTTPS
whenever Cerebrum is reached over a network; see [HTTPS](https.md).

## Accounts and sessions

- New accounts need an invite from an admin; the first account needs the setup
  token from `.env`. See [Accounts and invites](accounts.md).
- Passwords are stored as Argon2 hashes. After 5 wrong passwords for an account,
  the address they came from [has to wait](#limits-on-requests), and longer after
  each further one. The account isn't locked: its owner signs in from elsewhere.
- Signing in gives the browser a short-lived access token, kept in memory
  (10 minutes, `AUTH_ACCESS_TOKEN_TTL_MINUTES`), and a session cookie
  (30 days, `AUTH_REFRESH_TOKEN_TTL_DAYS`). The cookie is `HttpOnly` and
  replaced on each use; reusing an old one ends the whole session.
- A browser that signs in over HTTPS sends the session cookie only over HTTPS.
  One that uses plain `http://` gets a cookie without that protection, which
  `AUTH_COOKIE_SECURE=true` rules out; see [HTTPS](https.md#the-session-cookie).
- Deactivating an account in **Settings** ends its sessions and API tokens at
  once.

## Limits on requests

They stop someone who guesses passwords, and a script that got out of hand.
Past a limit the answer is 429, with the seconds to wait in `Retry-After`.

| What | Limit | Change with |
|---|---|---|
| Wrong passwords for one account, from one address | 5, then a wait of 5 seconds that doubles up to 15 minutes | |
| Wrong passwords for any account, from one address | 50, then a wait of up to 1 minute | |
| Signing in, signing up and renewing a session, per address | 300 a minute | `CEREBRUM_SIGN_IN_LIMIT` |
| Everything else, per token or session | 500 a second, and 1,000 at once | `CEREBRUM_API_LIMIT` |

Wrong passwords for one account are forgotten an hour after the last one, the
others after 15 minutes. A restart of the server doesn't clear them. `0` turns either of
the last two limits off.

**Behind a proxy of your own** (Caddy, Traefik, Tailscale serve), every request
comes from the proxy's address, so everybody shares one. Whoever can reach the
sign-in page can then use up the 300 requests a minute, or make the owner of an
account they know wait. Set `CEREBRUM_TRUSTED_PROXIES` to the address Cerebrum sees
the proxy at, and it counts the address in the proxy's `X-Forwarded-For` header
instead:

- The backend's log names the address to set at the first sign-in through such a
  proxy. One on the same machine as Docker is usually in `172.16.0.0/12`.
- The proxy must write that header itself, not pass on what the client sent. Caddy,
  Traefik and Tailscale serve do; nginx has to be [told to](https.md#reverse-proxy-with-a-domain).
- Name only your proxy: whoever is trusted can claim any address.

Until you set it, only wrong passwords for the same account make people wait, not
the 50 for any account.

## What the pages may do

The web server adds a content security policy, `Referrer-Policy`, which keeps a
note's address from the sites it links to, and `Permissions-Policy`, which turns
off the camera, microphone and location. `CEREBRUM_HSTS=true` adds
`Strict-Transport-Security`; see [HTTPS](https.md#https-only).

## API tokens and MCP

- A full personal API token can do anything its account can do through the
  API, except link a sign-in provider: read and change notes, create more
  tokens (a person's, not an agent's) and, for an admin, create invites, change vault access and
  deactivate accounts. Treat it like a password. Cerebrum stores only a hash
  of each.
- An agent account's token can't create tokens: only an admin creates them,
  in **Settings**. Revoking a leaked agent token therefore ends its access.
- A [read-only token](agents-and-access.md#read-only-tokens) can only read
  notes, even an admin's: it can't write, create tokens or do anything an
  admin can.
- A token can [end after some days and be for certain vaults
  only](agents-and-access.md#tokens-that-end-or-are-for-some-vaults), so a leaked
  one does less harm. An admin can require an end date for every new token.
- Give assistants a token from an account that isn't an admin: a read-only
  one when they only read, or an
  [agent account](agents-and-access.md#agents) with only the vaults they
  need. Create one token per assistant or script, so you can revoke them one
  at a time.
- If a token leaks, revoke it in **Settings**, then check **Personal API
  tokens**, the accounts list and **Vault access (admin)** for anything it
  created or changed.
- The MCP endpoint, `/api/mcp`, needs a bearer token: a personal API token,
  which is what assistants use, or a signed-in browser's short-lived access
  token. `MCP_ENABLED=false` turns it off.
- Anything that can write notes, an account or an AI assistant, can put any
  text in them. Cerebrum treats note content as untrusted when it shows it:
  diagrams are drawn in a restricted mode and cleaned before display, and
  the page loads nothing from other sites: images from other sites in notes
  are blocked (`CEREBRUM_ALLOW_REMOTE_IMAGES` shows them) and the font is
  served by Cerebrum itself. So a note an assistant wrote can't send what it
  contains to another server just by being opened.
- An assistant acts on what it reads, including instructions written into
  notes. For an assistant that only needs to read, give it a
  [read-only token](agents-and-access.md#read-only-tokens), and keep
  [backups](backups.md).

## Secrets

- `AUTH_JWT_SECRET` signs access tokens. Anyone who has it can sign in as any
  account, so keep it long, random and private; the install script generates
  one.
- `AUTH_SETUP_TOKEN` creates the first account. It stops working once an
  account exists, but works again if the database is ever lost.
- `.env` holds these secrets and the password of the database, and the database the
  password hashes. Keep them, and their backups, readable only by you.
- No other machine can reach the database that Compose runs. For a
  [server of your own](../reference/configuration.md#state-outside-the-vault) see to that
  yourself, and add `?sslmode=require` to its address when it is on another machine, so
  that nothing is sent unencrypted.
- An install that was once on 0.10 still has its old accounts file, `auth.sqlite3`, with
  password hashes, in `data/` or in the vault, in `.cerebrum/`. See
  [1.0.0](../upgrade/1.0.0.md#after-you-upgrade) for when to delete it. If
  another tool syncs or commits the vault, exclude `.cerebrum/` from it (for
  example in `.gitignore` or `.stignore`), or
  [move Cerebrum's state out of the vault](read-only-and-second-instance.md#move-cerebrums-state-out-of-the-vault).

### If a secret leaks

If `.env` or a backup gets out, replace `AUTH_JWT_SECRET` and
`AUTH_SETUP_TOKEN` with new random values (`openssl rand -hex 32`), and create
a new `OIDC_CLIENT_SECRET` at your identity provider if you use one. Give the
database another password as well: with a PostgreSQL server of your own, change it
there and in `CEREBRUM_DATABASE_URL`; otherwise change `CEREBRUM_DATABASE_PASSWORD` as in
[Troubleshooting](../help/troubleshooting.md#it-refuses-to-start-the-databases-password). Restart
with `docker compose up -d`, then check each account's API tokens and the
accounts list.

## Images and the vault

The server only serves files inside a note's `.attachments/` folder, or images
elsewhere in the vault, and neither from a hidden folder. It never serves its own
databases, files in hidden folders, or anything outside the vault.

## Reporting a security problem

Please report security problems privately through
[GitHub's security advisories](https://github.com/piurizza/cerebrum/security/advisories/new),
not in a public issue.
