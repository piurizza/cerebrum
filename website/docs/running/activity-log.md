# Activity log

The activity log records who changed which note and which admin actions were
taken, so a shared Cerebrum can answer "who deleted that?" and "who gave
`agent-alpha` access to `beta`?". It is off by default, and only admins can
read it.

It records changes. Who reads what is not recorded, unless an admin
[switches that on](#who-reads-what) for a vault.

## Who reads what

An admin can have a vault log who opens which note: **Settings**, **Vault access
(admin)**, **Log who reads notes in ...**, under the vault. It is off by default, and
works whether or not the activity log records changes.

!!! warning "Ask before you switch this on for people you work with"
    A record of what people read is personal data, and can count as watching them at
    work. In the EU the GDPR asks for a reason, for telling the people, and for a limited
    time. National rules can ask for more: in Italy, article 4 of the Workers' Statute
    can need an agreement with the unions or a permit first. This is not legal advice;
    ask someone who can give it.

- In the app, a line above each note and proposal of the vault says so, to everyone. A
  tab that was open already shows it when it is next looked at. Tell those who use only
  the API or an assistant yourself.
- An entry `read` names the account, the token, the channel, the time and the path. It
  is made for a note, an older version, a proposal, and an attached file that is not an
  image, in the app, over the API and by an assistant. Moving a note or restoring an
  older version hands out its text too, and counts.
- The app keeps a copy of every note for [offline](../features/offline.md) use, and
  fetches it when it loads. That is one entry for the vault, without a path and with
  `offline_copy` in its details: the person can read any of the notes from then on.
- The same note opened again within 10 minutes by the same account and token is one
  entry.
- **Not logged:** searches and the lines of notes they show, lists, tasks, images, and
  which notes are read offline. Someone with access to the server's
  files leaves no entry either. So the log is no proof that someone did not see
  something.
- Entries are deleted once a day when they are older than 90 days, sooner with a shorter [retention](#retention).
- The log shows them only when you choose **Who read what** under **Show**, or ask the API
  for the action `read`.
- Switching it on or off is always recorded, as `read-log-set`.

## Turn it on

An admin switches it on in **Settings**, on the **Server** tab, under
**Instance settings (admin)**: turn on **Activity log**, and optionally set
**Activity log retention** (see [Retention](#retention)). There is no restart.
See [Change settings in the app](settings-in-the-app.md).

Or set it in `.env` and apply it with `docker compose up -d`:

```sh
CEREBRUM_ACTIVITY_LOG=true
CEREBRUM_ACTIVITY_RETENTION_DAYS=90
```

The second line is optional. A variable that is set locks its field in
**Settings**, which then shows it read-only.

Nothing is recorded before you turn it on, apart from changes to settings and,
in a vault where that is switched on, [who reads what](#who-reads-what).
Turning it off again stops new entries and keeps the old ones, which you can
still read and download until [retention](#retention) deletes them.

## What it records

Each entry has a time, the account, the token, the channel, the vault, an
action and, for a note, its path. A settings change also has a detail naming
the field and its old and new value.

- **Account** is who acted. An [agent account](agents-and-access.md#agents)
  shows under its own name.
- **Token** is the API token used, by its name, and **session** when the
  person was signed in to the web app.
- **Channel** is `web` for the web app, `api` for a personal API token over
  the REST API, and `mcp` for an assistant connected over
  [MCP](../agents/mcp-setup.md).

A change is recorded after it succeeded, so a refused or failed one leaves no
entry.

### Note changes

| Action | When |
|---|---|
| `create` | A note was created. |
| `edit` | A note was saved, appended to or changed by an assistant. |
| `move` | A note was moved or renamed. One entry, with the new path. The links it rewrote in other notes are not logged. |
| `folder-move` | A folder was moved or renamed. One entry, with the new path, the old one and the number of notes. |
| `delete` | A note was deleted. The details name its path in the trash. |
| `restore` | A deleted note was put back, or an older version of a note, which the details name. |
| `purge` | A deleted note was removed from the trash for good. What the daily job removes is not logged. |
| `propose` | A change was [proposed](../features/proposals.md), or a proposal changed. An accepted one is a `create`, `edit` or `delete` by whoever accepted it, whose details name who proposed it. |
| `withdraw-proposal`, `reject-proposal` | A proposal was withdrawn by its author, or rejected. |
| `attach` | An image or file was uploaded to a note. |
| `tag-rename` | A tag was renamed. One entry, whose details name both tags and the number of notes. |
| `task-add` | A task was added. |
| `task-done` | A task was ticked. |
| `task-undone` | A task was unticked. |
| `read` | A note was opened, in a vault that [logs reads](#who-reads-what). |

### Admin actions

Access and settings changes are also made by vault owners and maintainers, not
only admins. Each entry names the account that made the change and, when it came
from an API token, the token.

| Action | When |
|---|---|
| `read-log-set` | The log of [who reads what](#who-reads-what) was switched on or off for a vault. Recorded even while the log is off. |
| `access-rule-set` | A vault access rule was added or changed. |
| `access-rule-removed` | A vault access rule was removed. |
| `emergency-access` | An admin took [emergency access](agents-and-access.md#admins-who-need-a-rule) to a vault. The details have the reason and the end. Recorded even while the log is off. |
| `emergency-access-ended` | It was ended before its time. |
| `group-rule-set` | What a group of the sign-in provider gets in a vault was set. |
| `group-rule-removed` | Such a rule was removed. |
| `vault-default-access-set` | A vault's default access, for people without a rule, was set or cleared. |
| `vault-review-period-set` | A vault's review period was set or cleared. |
| `agent-created` | An agent account was created with its first token. |
| `agent-responsible-changed` | An agent account was handed to another responsible person. |
| `token-created` | A token was created, for anyone's account. |
| `token-revoked` | A token was revoked, for anyone's account. |
| `invite-created` | An invite was generated. |
| `account-deactivated` | An account was deactivated. |
| `account-reactivated` | A deactivated account was let in again. |
| `account-erased` | The personal data of an account was erased. |
| `password-reset-created` | An admin made a link that sets a new password for an account. |
| `password-reset` | An account set a new password with such a link. |
| `vault-created` | A vault was created in the app, with `adopted` set when the folder already existed. |
| `vault-removed` | A vault created in the app was removed. |
| `vault-restored` | A removed vault was restored, with `adopted` set when its folder was still there. |
| `settings.changed` | An instance setting was changed in **Settings**: one entry per field, with the field, its old value and its new one. |
| `vault.preferences_changed` | A vault's preference was changed in **Settings**: one entry per field, with the field, its old value and its new one. |

The two settings entries are recorded even while the log is off, so a change to
the log's own switch or retention always leaves a trace. The switch governs
note changes and the other actions.
With `CEREBRUM_ADMINS_USE_EVERY_VAULT=false` every admin action is recorded, and an
admin doesn't see the paths of notes in vaults they
[can't read](agents-and-access.md#admins-who-need-a-rule).

An entry holds names and ids, never a token or an invite, nor a hash of one.

## Read it in Settings

**Activity log (admin)** in **Settings** lists the entries, newest first.
Narrow it with the **Vault**, **Account**, **From** and **To** fields. Both
days are included. Times show in your browser's time zone, not the server's
**Time zone** setting. **Load older entries** shows more.

A settings change shows what it changed under its action, such as
`Time zone: not set → Europe/Rome`.

When the log is off, a notice says so above the list. Entries recorded earlier
stay readable and downloadable.

## Download it

**Download CSV** saves what the filters show, as `activity.csv`, with one line
per entry and these columns: `time`, `account`, `token`, `channel`, `vault`,
`action`, `path` and `detail`. `detail` is the JSON the entry stored, such as
`{"field": "timezone", "new": "Europe/Rome", "old": null}`, and is empty for most
entries. Times are UTC, in ISO form, so a file reads the same
wherever it is opened.

A cell that would start with `=`, `+`, `-` or `@`, or with a tab or a carriage
return, gets a `'` in front. Without it a spreadsheet would run a note path
such as `=SUM(A1)` as a formula.

## Names stay with the entries

Cerebrum never deletes a token or an account, so an old entry always has a
name, unless the account was [erased](accounts.md#erasing-an-account):

- A revoked token reads `name (revoked 2026-03-02)`.
- A deactivated account reads `name (deactivated)`.

## Retention

By default every entry is kept. Set **Activity log retention** in **Settings**
(or `CEREBRUM_ACTIVITY_RETENTION_DAYS`) to delete the older ones: Cerebrum
removes entries older than that many days at startup and then once a day, in
small batches that don't slow sign-ins. **Keep forever** keeps everything; so
does a blank variable. In **Settings**, `0` also means keep forever, but the
variable refuses `0`.

Retention applies whether the log is on or off, and a change takes effect at the
next daily pass. A short retention can delete the entry that recorded the
change. Download the log first if you need an older record: a deleted entry
can't be brought back.

An admin can switch the log off or shorten the retention from the app. If you
need a log nobody can cut short that way, set `CEREBRUM_ACTIVITY_LOG` and
`CEREBRUM_ACTIVITY_RETENTION_DAYS` in `.env`: a variable that is set locks its
field in **Settings**. In the app, retention is at most 36500 days (100 years).

The log lives in the accounts database, so
[backing it up](backups.md) covers it.

## Over the API

Both routes are for admins only. A [read-only token](agents-and-access.md#read-only-tokens)
or one for certain vaults is refused, an admin's too.

| Route | What it does |
|---|---|
| `GET /api/activity` | A page of entries, newest first, with `enabled` and `retention_days`. Filters: `vault`, `user_id`, `since`, `until` (UTC ISO times, `since` included and `until` not), `action` (such as `delete`), `path` (entries whose note path starts with it; a move also matches by its old path; an upload is logged under `plan.attachments/...`, so use `path=projects/plan`, without `.md`, to include it), and `cursor` with `limit` for paging. |
| `GET /api/activity.csv` | The same filters, as a CSV stream. |

See the [REST API](../reference/rest-api.md) for the full shapes.
