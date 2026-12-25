# Vault access and agents

One Cerebrum can be shared memory for a small team: its people, and the AI
agents that work for them. An admin decides who may read or write each vault,
gives each agent an account of its own, and hands out tokens that can only
read.

None of this is needed for one person. Without rules, and with
`CEREBRUM_MAIN_VAULT_ACCESS` unset, every person can read and write the main
vault and only admins can use the [extra vaults](several-vaults.md), as
before.

## How access is decided

For each account and each vault, Cerebrum asks in this order:

1. **Admins** act as the owner of every vault. A rule can't be set on an
   admin's account (409), and one stored before it became an admin is ignored.
   This can be [changed](#admins-who-need-a-rule).
2. **A rule** on the account and the vault gives its level: **No access**,
   **Read**, **Propose**, **Write**, **Maintainer** or **Owner**.
3. **Without a rule,** a person gets the higher of what
   [their groups](identity-provider.md#vaults-for-a-group) at the sign-in provider give
   and the vault's default: on the main vault
   what `CEREBRUM_MAIN_VAULT_ACCESS` says (`write` unless you set it), and on
   every other vault nothing, unless the vault's owner set one. **An agent
   gets nothing without a rule:** a vault's default is for people, so an agent
   reaches a vault only through a rule of its own.
4. **A [read-only vault](read-only-and-second-instance.md)** lets everyone,
   admins too, only read.

The levels are a ladder, each including the ones below it. **Read** reads
notes. **Propose** suggests changes, which wait for someone with write access; see
[Proposals](../features/proposals.md). **Write** changes notes. **Maintainer** can also set the
vault's review period, and **Owner** manages who may use the vault (see
[Vault owners](#vault-owners)). An agent never gets more than **Write**.

A vault an account can't use looks like one that doesn't exist: the web app
shows "Vault not found", the REST API answers 404, and an assistant gets the
same error as for a made-up name. A change to a rule applies at the account's
next request, with no need to sign in again.

## The example

This page follows one setup: a small group keeps shared notes in the main vault,
and each team has a vault of its own.

| Vault | What it holds |
|---|---|
| `shared` | The shared notes. The main vault: everyone reads it, admins edit it. |
| `alpha` | The alpha team's notes, which their agent `agent-alpha` also reads and writes. |
| `beta` | The beta team's notes, which nobody else may see. |

The end result:

| Account | `shared` | `alpha` | `beta` |
|---|---|---|---|
| Admins | Write | Write | Write |
| `alpha-lead` | Read | Write | No access |
| `beta-lead` | Read | No access | Write |
| `agent-alpha` | No access | Write | No access |

## Set it up

1. **Serve the vaults.** Add `alpha` and `beta` as extra vaults, as in
   [Several vaults](several-vaults.md#set-it-up), and set the main vault's
   default in `.env`:

    ```sh
    CEREBRUM_VAULT_NAME=shared
    CEREBRUM_VAULTS=[{"name": "alpha", "path": "/data/vaults/alpha"}, {"name": "beta", "path": "/data/vaults/beta"}]
    CEREBRUM_MAIN_VAULT_ACCESS=read
    ```

    Apply it with `docker compose up -d`. `read` lets every account read
    the shared notes and only admins change it.

2. **Invite the people, then give them access.** Under **Accounts (admin)**
   in **Settings**, choose **Generate invite** and send it, as in
   [Accounts and invites](accounts.md#inviting-people). An invite carries no
   access, so once `alpha-lead` has registered, open
   **Vault access (admin)** and, under `alpha`, pick `alpha-lead` and
   **Write**, then **Add access**. Do the same for `beta-lead` under `beta`.

3. **Create the agent.** Under **Agents (admin)**, choose **New agent** and
   fill in:

    | Field | Value |
    |---|---|
    | **Username** | `agent-alpha` |
    | **Token name** | The tool that will use it, such as `assistant` |
    | **Vault** | `alpha` |
    | **Role in that vault** | **Write** |

    For an agent that only reads, also tick **Read-only token**. Choose
    **Create agent**. The token is shown once: copy it now. Connect the agent
    with it as in [Connect an assistant](../agents/mcp-setup.md).

The agent reaches `alpha` and nothing else, whatever
`CEREBRUM_MAIN_VAULT_ACCESS` or a vault's default says, because it has a rule
there only. When you add a vault later, the new vault starts with no access for
everyone but admins.

## Vault access in Settings

**Vault access (admin)** has one block per vault, the main vault first:

- **People without a rule** shows what a person without a rule gets there:
  the main vault's default on the main vault (`CEREBRUM_MAIN_VAULT_ACCESS`
  when it is set, else the default saved in the app, else **Write**),
  **No access** on the others, unless the vault has a default of its own. It
  doesn't apply to agents: an agent needs a rule. While the variable is set,
  the main vault's default is read-only here and says "Set on the server by
  `CEREBRUM_MAIN_VAULT_ACCESS`."; see
  [The main vault default](#the-main-vault-default).
- **Admins** lists the admin accounts, with **Write everywhere**.
- Each rule has a row. Changing its **Role** saves at once. **Remove** drops
  the rule, so a person gets the vault's default again and an agent loses
  the vault.
- **Add access** gives an account a rule. Admins and deactivated accounts
  aren't offered.

A **No access** rule on the main vault keeps one account out of it even when
everyone else gets `write` there.

A vault an admin creates in the app (see
[Create vaults in the app](several-vaults.md#create-vaults-in-the-app))
starts with no rules, so only admins can use it. Add the account's or agent's
rule as for any other vault. Removing such a vault keeps its rules, and
restoring it brings them back.

Rules and a vault's default belong to the vault, not to its name. Cerebrum
tells vaults apart by an identity it keeps in the accounts database:

- Rules on the main vault follow it when you rename it with
  `CEREBRUM_VAULT_NAME`, or move its folder.
- An extra vault you take out of `CEREBRUM_VAULTS` keeps its rules, and its
  block stays, marked as not served: they give nothing until it is back. Only
  **Remove** works there. List it again with the same `path` and its rules and
  default are back.
- A name that comes back for a **different folder** is a different vault. If
  an extra vault was out of `CEREBRUM_VAULTS` at a restart and returns under
  the same name with another `path`, it starts with no rules and no default,
  and the old ones stay with the old identity, out of the list. The same goes
  for a vault an admin creates in the app under the name of an extra vault
  that left. Changing the `path` of a vault that stays listed at every restart
  keeps its rules, as moving a folder should. A name that is also the main
  vault's new name belongs to the main vault from then on.

## Vault owners

A vault's access isn't only for admins to set. An account with the **Owner**
level on a vault can, for that vault only:

- give any account a rule, up to **Owner** for a person and **Write** for an
  agent, change it and remove it;
- set what people without a rule get there (**No access**, **Read** or
  **Write**, never more), which replaces the instance default
  for that vault. It never applies to agents, which need a rule;
- set the vault's review period, on the [Review page](../features/review.md).

A **Maintainer** can set the review period and nothing else. Neither can touch
another vault's access, and neither needs to be an admin. A member who owns a
vault sees an **Access** tab in **Settings**, with a block for each vault they
own and a list of usernames to pick from. An account that owns nothing sees no
such tab and can't list accounts.

An agent never gets more than **Write**, so it can't be a maintainer or owner,
and an agent's token can never change access. Access changes work from a
signed-in session or from an API token owned by a person; the
[activity log](activity-log.md) records that person and names the token. A
read-only token, or one [with an end date or for certain vaults](#tokens-that-end-or-are-for-some-vaults),
can't make them.

A vault keeps an owner: an owner who isn't an admin can't remove or lower the
last owner rule on their vault, not even their own, until another account is
made owner. An admin can, and a vault with no owner rule is managed by admins
only.

## The main vault default

What a person without a rule gets on the main vault comes from
`CEREBRUM_MAIN_VAULT_ACCESS`, or, when that is blank, from the default an
admin or the vault's owner saved in the app, or `write`. Agents are not
covered: an agent reaches the main vault only through a rule.

| Value | Every person without a rule |
|---|---|
| `write` (default) | Reads and writes the main vault, as before. |
| `read` | Reads it. |
| `none` | Doesn't see it. |

**Instance settings (admin)** in **Settings** shows the value in use, as
**Main vault access without a rule**, read-only. Change it in the main
vault's **Access** panel, under **People without a rule**, unless the variable
is set.

A variable that is set wins. It locks the default in both **Access** panels
(the admin's and an owner's): they show it read-only, with "Set on the server
by `CEREBRUM_MAIN_VAULT_ACCESS`.", and a request to change it is refused with
409. A default saved in the app before is kept and shown as "Your saved
default (...) applies if `CEREBRUM_MAIN_VAULT_ACCESS` is removed." with a
**Clear** button. Remove the line from `.env` and run `docker compose up -d`
to use it. A blank variable counts as unset. Other vaults have no variable, so
their default is always set in the app.

An account that can't use the main vault opens its first vault instead, or
a "No vaults available" page when it has none. Its offline copy of the main
vault is deleted at the next sync with a connection.

## Agents

An agent account is an account for a program, such as an AI assistant. It has
no password and can't sign in: it works through its API tokens only. Its
tokens start with `ag_`, `ro_` for a read-only one, or `li_` for one with an
end date. Give each agent its own account, with only the
vaults it needs, rather than a person's token: then a leaked token reaches
one team's notes, and you can tell the agent apart from the people.

- **More vaults:** add the agent under **Vault access (admin)**, as you would
  a person.
- **More tokens:** under **Agents (admin)**, each agent has its token list.
  Give the token a name and choose **Generate token**, with **Read-only**
  ticked for a token that may only read. One token per tool lets you revoke
  them one at a time.
- **Stop an agent:** **Revoke** one of its tokens, or **Deactivate** the
  account under **Accounts (admin)**, which ends all of them at once.

Every agent has a **responsible person**: the admin who created it, unless
an admin names another. When that person is deactivated, or the agent has
none, every token of the agent is refused, with a message saying an admin must
assign a new responsible person, until one is assigned. Settings has no screen
for this yet; an admin sets it with
`PUT /api/accounts/{account_id}/responsible-person` and
`{"responsible_user_id": 3}`, naming a person, never another agent.

An admin creates tokens for agent accounts only. A person's tokens are theirs:
an admin can list and revoke them with **Tokens** next to the account under
**Accounts (admin)**, but not create one, so no admin can make a credential
that acts as someone else. A token an admin created is marked
**Made by an admin**.

To see what an agent changed, turn on the [activity log](activity-log.md): it
records each note an agent writes, under the agent's account and the name of
the token it used.

## Read-only tokens

Any account can create a token that may only read: tick **Read-only** next to
**Generate new token** under **Personal API tokens**. A read-only token starts
with `ro_`.

It reads notes, search, the graph and tasks in every vault its account can
use. Everything else is refused, for an admin's token too: saving or deleting
notes, tasks and images, creating or listing tokens, account settings and
every admin action. An assistant connected with it still sees the writing
tools, and each call fails without writing.

Use one for an assistant that only needs to read your notes. It reads
everything your account can. For less, tick the vaults it needs as well.

## Tokens that end, or are for some vaults

When you create a token, **Ends after (days)** sets when it stops working; empty
means never. With several vaults, **Only for these vaults** limits it to the ones
you tick, whatever else your account may use, now or later. Such a token starts
with `li_`.

- After its last day every call answers 401 and says that the token expired.
- A token for certain vaults answers for the others as if they didn't exist, and
  it can't manage tokens, accounts, vaults or settings, an admin's included.
- A token with an end date can't change tokens, accounts, access, vaults or
  settings, as what it set up would outlive it. An admin's can still read them.
- A vault that is removed, and one made later with the same name, are not reached.

An admin can require an end date: **Longest token lifetime** on the **Server** tab
is the most days a new token may last. Tokens made before keep working.

A version of Cerebrum before 0.9.0 refuses these tokens, as it doesn't know their
limits.

## Admins who need a rule

By default an admin can open every vault. Set
`CEREBRUM_ADMINS_USE_EVERY_VAULT=false` in `.env` and apply it with
`docker compose up -d`, and an admin is like any other account when it comes to
notes: a rule, a group or the vault's default decides. Admins still manage every
vault: who may use it, its preferences, removing it.

- **An admin can't change the rule of their own account.** An owner of the vault or
  another admin does. A vault that an admin creates in the app is theirs.
- **Emergency access:** an admin who has to look without a rule opens **Settings**,
  **Access**, and gives a reason and a time, 24 hours at most. They can then
  read the vault, not change it. Its owners see who does and why, for 30 days after
  it ended, and can end it.
- **It is in the [activity log](activity-log.md),** even while the log is off, and so
  is every change of access.
- **The log keeps paths to itself.** An admin sees that a note was changed in a vault
  they can't read, and by whom, not which note.

This keeps an admin from reading by accident or unnoticed. It doesn't stop one who
means to. They can give a vault to an account they made, to a group they are in, or
to everyone; make a link that sets a new password for someone; or make a token for an
agent that has the vault. The log shows each of these, the token under the agent and
not under the vault. Whoever runs the server can read the files, and can shorten how
long the log is kept: set `CEREBRUM_ACTIVITY_RETENTION_DAYS`, so that it can't be
done in the app. The [offline copy](../features/offline.md) of a vault stays on the
admin's device until the web app next loads after the access ended.

Choose the owners of your vaults before you turn this on, and check that you know
their accounts.

## Over the API

`GET /api/vaults` and the `list-vaults` tool report the account's `role` in
each vault: `read`, `propose`, `write`, `maintainer` or `owner`. Admins show
as `owner`, a read-only token or a read-only vault shows `read`, and an agent
never shows more than `write`. `role` is a level on the ladder, so compare
against the ladder, not for equality: "at least write" is `write`,
`maintainer` or `owner`, and `role == "write"` misses the other two. Before
0.8.0 it was `read` or `write` only; see [0.8.0](../upgrade/0.8.0.md).
`read_only` is true when the account can neither change notes nor propose it: below
`propose`. `manages` is `owner`
or `maintainer` for a person who manages the vault's access, whatever
`role` says, and `null` for an agent, a read-only token, one for certain vaults and anyone
else.

Every screen above has a route in the [REST API](../reference/rest-api.md),
for admins only, named by vault name, the main vault included:

| Route | What it does |
|---|---|
| `GET /api/vault-rules` | Every rule. |
| `PUT /api/vault-rules/{user_id}/{vault}` | Sets a rule, with `{"role": "write"}`, `read`, `propose`, `maintainer`, `owner` or `none`. |
| `DELETE /api/vault-rules/{user_id}/{vault}` | Removes a rule. |
| `POST /api/accounts/agents` | Creates an agent, its rule and its first token. |
| `GET /api/accounts/{account_id}/tokens` | Lists any account's tokens. |
| `POST /api/accounts/{account_id}/tokens` | Creates a token for an agent account; 403 for a person's. |
| `DELETE /api/accounts/{account_id}/tokens/{token_id}` | Revokes any account's token. |
| `GET /api/instance-settings` | The instance settings, including the main vault's default access, as Settings shows them. |
| `PUT /api/instance-settings` | Changes the activity log, its retention and the time zone. See [Change settings in the app](settings-in-the-app.md). |

A vault's owners (and admins) have the same for one vault, and its
maintainers the review period:

| Route | Who | What it does |
|---|---|---|
| `GET /api/vaults/{vault}/rules` | Owner | The vault's rules. |
| `PUT /api/vaults/{vault}/rules/{user_id}` | Owner | Sets a rule, with `{"role": "read"}` (any level). |
| `DELETE /api/vaults/{vault}/rules/{user_id}` | Owner | Removes a rule. |
| `GET /api/vaults/{vault}/group-rules` | Owner | What the sign-in provider's groups give there, and how many accounts are in each. |
| `PUT /api/vaults/{vault}/group-rules` | Owner | Sets one, with `{"group": "/teams/hr", "role": "read"}` (or `propose`, `write`). |
| `DELETE /api/vaults/{vault}/group-rules?group=…` | Owner | Removes one. |
| `GET /api/vaults/{vault}/emergency-access` | Owner | The admins who read it, now or in the last 30 days, with [emergency access](#admins-who-need-a-rule), and why. |
| `POST /api/vaults/{vault}/emergency-access` | Admin | Takes it, with `{"reason": "Ana is ill", "hours": 2}`. |
| `DELETE /api/vaults/{vault}/emergency-access/{user_id}` | Owner | Ends it. |
| `GET /api/vaults/{vault}/policy` | Maintainer | The vault's default access and review period, with `locked`, `env_var` and `shadowed` for a default a variable sets. |
| `PUT /api/vaults/{vault}/access-default` | Owner | Sets what people without a rule get (agents need a rule), with `{"access_without_rule": "read"}` or `null` for the instance default. A value on the main vault is refused with 409 while `CEREBRUM_MAIN_VAULT_ACCESS` is set; `null` still clears a saved one. |
| `PUT /api/vaults/{vault}/read-log` | Admin | Logs [who reads what](activity-log.md#who-reads-what), with `{"logs_reads": true}`, or stops. |
| `PUT /api/vaults/{vault}/review-period` | Maintainer | Sets the review period, with `{"review_period_days": 30}` or `null`. |
| `GET /api/account-directory` | Owner of any vault | Usernames and ids to give access to. |

For example, creating `agent-alpha` with an admin's token:

```sh
curl -X POST https://<your-address>/api/accounts/agents \
  -H "Authorization: Bearer <admin token>" \
  -H "Content-Type: application/json" \
  -d '{"username": "agent-alpha", "token_name": "assistant", "vault": "alpha", "role": "write"}'
```

The answer holds the new token in `token`, once. Add `"read_only": true` for
a read-only first token.

## Limits

- **Invites carry no access.** Invite first, then add the rules once the
  account exists.
- **No per-folder rules.** Use one vault per team, or per agent.
- **Adding a vault needs a restart,** as in [Several vaults](several-vaults.md).
