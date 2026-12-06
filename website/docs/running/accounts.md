# Accounts and invites

Every person has their own account. Accounts, sessions and API tokens are
stored by Cerebrum itself, in its accounts database.

Every account can read and edit the main vault. If the server has
[extra vaults](several-vaults.md), only admins can see and use them. That
includes accounts made admin through an identity provider's admin group
(`OIDC_ADMIN_GROUP`), and every API token an admin creates, so an assistant
connected with an admin's token reaches every vault. There are no per-folder
permissions. If you invite other people, keep notes meant to stay private in
an extra vault.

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

## Your account

In **Settings** you can:

- change your password;
- create and revoke **personal API tokens**, for
  [AI assistants over MCP](../agents/mcp-setup.md) and scripts. A token is
  shown once, when you create it, and starts with `cbm_pat_`.
- link your account to an [identity provider](identity-provider.md), when one
  is set up.

Sessions last 30 days (`AUTH_REFRESH_TOKEN_TTL_DAYS`) and survive closing the
browser. **Log out** ends the session on that device.

After 5 wrong passwords in a row, an account is locked for 15 minutes.

## Deactivating an account

An admin can **Deactivate** an account in **Settings**. Its sessions and API
tokens stop working at once. You can't deactivate your own account, or the
last active admin who has a password.

## Lost the admin password?

Cerebrum has no password reset. If you still have another admin account, use
it. Otherwise see [Troubleshooting](../help/troubleshooting.md#locked-out-of-the-only-admin-account).
