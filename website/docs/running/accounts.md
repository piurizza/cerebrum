# Accounts and invites

Every person has their own account. Accounts, sessions and API tokens are
stored by Cerebrum itself, in its accounts database.

Admins can use every vault. Every other account can read and edit the main
vault, and doesn't see the [extra vaults](several-vaults.md), until an admin
changes that with an access rule or `CEREBRUM_MAIN_VAULT_ACCESS`; see
[Vault access and agents](agents-and-access.md). Accounts made admin through
an identity provider's admin group (`OIDC_ADMIN_GROUP`) count as admins, and
an assistant connected with an admin's token reaches every vault. There are
no per-folder permissions: keep notes meant for fewer people in a vault of
their own.

## Where things are in Settings

**Settings** has up to six tabs, and a link can open one directly (`/settings#vaults`).
Everyone sees **Account**: change password, the sign-in provider, personal
API tokens and **Appearance**. Admins also see **Access** (accounts, vault access, agents),
**Preferences** (each vault's note preferences), **Vaults** and **Server**
(instance settings and the activity log). A person who maintains or owns a
vault sees **Preferences**, and an owner sees **Access**, for their vaults only. Anyone who may write to a
vault sees **Trash**, with its deleted notes.
See [Change settings in the app](settings-in-the-app.md).

### Themes

**Appearance** offers six colour themes for the device you are on: three
light (Parchment, Paper and a high-contrast one) and three dark (Ember,
Midnight and a high-contrast one). The choice applies at once and is kept in
the browser, so each device can differ. The sun or moon button at the
foot of the sidebar switches between the last light and the last dark theme you picked.
Diagrams follow only light or dark, so they look the same in every theme of a
kind.

## The first account

The first account is created with the invite token in `AUTH_SETUP_TOKEN` in
`.env`; the install script prints it. Open Cerebrum, choose **Register**, and
paste it as the **Invite token**. That account is an admin.

That token only works while there are no accounts. Once the first one exists,
everyone else needs an invite from **Settings**.

## Inviting people

As an admin, open **Settings**, then **Generate invite** under **Accounts
(admin)**. Send the token to the person; they choose **Register**, pick a
username and password, and paste it. Each invite works once, for 7 days.

An invite carries no vault access: once the person has registered, give them
the vaults they need under **Vault access (admin)**. For an AI agent, create
an [agent account](agents-and-access.md#agents) instead of inviting anyone.

## Your account

In **Settings** you can:

- change your password;
- create and revoke **personal API tokens**, for
  [AI assistants over MCP](../agents/mcp-setup.md) and scripts. A token is
  shown once, when you create it. Tick **Read-only** for a token that may
  only read notes; it starts with `ro_`, and a full one with `cbm_pat_`. You can
  also set when it ends and the vaults it is for. See
  [Read-only tokens](agents-and-access.md#read-only-tokens).
- link your account to an [identity provider](identity-provider.md), when one
  is set up.

Sessions last 30 days (`AUTH_REFRESH_TOKEN_TTL_DAYS`) and survive closing the
browser. **Log out** ends the session
on that device: the server refuses its session cookie from then on, and the
notes kept there for [offline reading](../features/offline.md) are deleted. An
access token already in use works until it expires, at most 10 minutes later
(`AUTH_ACCESS_TOKEN_TTL_MINUTES`). Logging out without a connection takes effect
on the server the next time Cerebrum is opened there with one.

After 5 wrong passwords for an account you have to wait before the next try, at
first for 5 seconds. See [Limits on requests](security.md#limits-on-requests).

## A new password for someone else

An admin can make a link that lets a person set a new password: **Settings**,
**Accounts (admin)**, **Reset password** next to the account. The link works once,
for 24 hours, and a newer one replaces it. Give it to that person only, as whoever
has it can sign in as them. Using it ends their sessions, within 10 minutes where one
is open just then. Their API tokens stay: if someone else had the password, look
through them too, under **Tokens** next to the account. With an
[identity provider](identity-provider.md), have them also check in their own settings
that the account is linked to them and not to someone else.

The link holds the address you have Cerebrum open at, so make it at an address the
person can open too. There is no such link for your own account, for an agent, or for
someone who signs in with an [identity provider](identity-provider.md) only. An API
token can't make one.

## Deactivating an account

An admin can **Deactivate** an account in **Settings**. Its sessions and API
tokens stop working at once. You can't deactivate your own account, or the
last active admin who has a password.

**Reactivate** lets it in again, with the same password and the same vaults. The old
sessions and tokens stay revoked, except that a page open during the last 10 minutes
goes on until those are over. The person's [agents](agents-and-access.md#agents) work
again, with the tokens they had.

To stop one token without deactivating anyone, choose **Tokens** next to the
account and **Revoke** it. An admin can list and revoke a person's tokens but
not create one; tokens are created only by their owner, or by an admin for an
[agent account](agents-and-access.md#agents).

## Erasing an account

**Erase**, next to a deactivated account, removes for good who it was: the username,
the password, the link to an identity provider, its groups and access rules, the names
of its tokens, and its open proposals. The account can't come back, and its username is
free.

What it did stays, under a name such as `erased-7`: entries of the activity log,
proposals that were decided, and versions in the [history](note-history.md),
which hold the number. Cerebrum can't remove a name from everywhere, so look
yourself in:

- the paths of notes, and the reasons people gave for a proposal, for rejecting one or
  for [emergency access](agents-and-access.md#admins-who-need-a-rule);
- the names of the person's agents;
- the text and the properties of notes, their history included;
- backups, and copies on people's devices;
- the server's logs, and the identity provider.

## Lost the admin password?

Another admin can make you a [link](#a-new-password-for-someone-else). If there is no
other admin, see
[Troubleshooting](../help/troubleshooting.md#locked-out-of-the-only-admin-account).
