# Change settings in the app

Some settings can be changed in **Settings**, with no `.env` edit and no
restart. A change applies at once on the server.

There are two kinds:

- **Instance settings** are the activity log, how long it is kept, the time
  zone and the longest an API token may last. Admins change them on the **Server** tab.
- **Vault preferences** are a vault's daily note folder, templates folder, link
  format and home note. Admins, and each vault's maintainers and owners,
  change them on the **Preferences** tab.

Everything else, such as ports, sign-in and the paths of the vault, stays in
`.env`. The [configuration reference](../reference/configuration.md) marks the
variables that can also be changed in the app.

## Instance settings

Under **Instance settings (admin)** on the **Server** tab, an admin sees:

| Setting | What it does | Variable |
|---|---|---|
| **Activity log** | Records note changes and admin actions. See [Activity log](activity-log.md). | `CEREBRUM_ACTIVITY_LOG` |
| **Activity log retention** | Days an entry is kept. **Keep forever** keeps every entry. | `CEREBRUM_ACTIVITY_RETENTION_DAYS` |
| **Time zone** | The zone whose "today" an assistant's task tools use when it gives no date. **Server's zone** uses the server's own, and the list shows its name, such as **Server's zone (UTC)**. It is UTC in Docker. | `CEREBRUM_TIMEZONE` |
| **Longest token lifetime** | The most days a new API token may last. Empty sets no limit. See [Tokens that end](agents-and-access.md#tokens-that-end-or-are-for-some-vaults). | `CEREBRUM_TOKEN_MAX_DAYS` |

The settings you can change are under **Editable here**. Those a variable
sets are under **Set in the environment (read-only)**. **Save** sends only
what you changed. **Reset** removes a saved value and says what the field goes back to, such as **Reset to default (Kept forever)**. Switching the log
off, or keeping fewer days, asks you to confirm first.

The time zone also decides which notes the [Review page](../features/review.md)
lists as due. For daily notes and tasks, the web app uses your device's date.

An admin can switch the log off or shorten the retention here, which also
shortens what an operator may have wanted to keep. If you need a
tamper-resistant log, set `CEREBRUM_ACTIVITY_LOG` and
`CEREBRUM_ACTIVITY_RETENTION_DAYS` in `.env`: that locks both fields in the app.
Retention is at most 36500 days (100 years).

Retention is applied once a day, so a shorter retention deletes the older
entries at the next daily pass, not at once. See
[Retention](activity-log.md#retention).

## Vault preferences

The **Preferences** tab has one block for each vault you may change, the main
vault first, marked **Main vault**:

| Preference | What it does | Variable (main vault) |
|---|---|---|
| **Daily note folder** | Where **Today** creates daily notes. | `CEREBRUM_DAILY_NOTE_FOLDER` |
| **Templates folder** | The folder whose notes are offered as templates. | `CEREBRUM_TEMPLATES_FOLDER` |
| **Link format** | **Markdown links** or **Wikilinks**: what the editor's `[[` picker inserts and what assistants are asked to write. | `CEREBRUM_LINK_FORMAT` |
| **Home note** | The note the vault opens on. Empty opens the tag browser. | `CEREBRUM_HOME_NOTE` |
| **Daily note heading** | How a new [daily note](../features/daily-notes.md) writes its date. Empty is the full date. | `CEREBRUM_DAILY_HEADING` |

A folder or note is a path inside the vault, with no leading `/`, no `..`
and no hidden folder such as `.cerebrum`.

Who may change them:

- An admin, for every vault.
- A person who is **Maintainer** or **Owner** of a vault, for that vault. They
  see only the vaults they manage.
- Nobody else, and never an agent or a token that is read-only, has an end date
  or is for certain vaults, whatever its access. A person with only **Write** sees no **Preferences** tab.

Notes you create after a save use the new folders at once. A device that
already has the old values, such as the phone app or the desktop app, keeps
them until it next starts or you sign in again.

## A variable wins

If a variable sets a field, the app can't change it. For each field, the first
of these that applies is used:

1. **A variable** that is set and not blank. The field is read-only and says
   "Set on the server by `CEREBRUM_LINK_FORMAT`." A key in a vault's
   `CEREBRUM_VAULTS` entry does the same for that vault only, and the field
   says it is set by `CEREBRUM_VAULTS`.
2. **A value saved in the app.**
3. **The main vault's variable,** for a vault other than the main vault: "Follows
   the main vault's server setting." **Reset** goes back to this, and its
   button says **Reset to the main vault's setting**.
4. **The built-in default.**

Two details:

- A blank variable counts as unset. `CEREBRUM_LINK_FORMAT=` locks nothing.
- Other vaults follow only the main vault's *variables*, never what is saved
  for the main vault in the app. Changing the main vault's preferences never
  changes another vault. The home note is never followed, since a note path
  means nothing in another vault.

A value you saved before a variable locked the field is kept. The field says
"Your saved value (`wikilink`) applies if `CEREBRUM_LINK_FORMAT` is removed."
Choose **Clear** to drop it, or remove the line from `.env` and run
`docker compose up -d` to use it.

The main vault's default access, **People without a rule**, follows the same
rule: while `CEREBRUM_MAIN_VAULT_ACCESS` is set, it is read-only in the **Access**
panels, and the value saved in the app applies once the variable is removed. On
the **Server** tab it is listed read-only and says either "Set on the server by
`CEREBRUM_MAIN_VAULT_ACCESS`" or, when no variable sets it, to change it in the
**Access** tab.
See [Vault access and agents](agents-and-access.md#the-main-vault-default).

!!! note "An install that already sets these variables"
    If your `.env` sets any of them, those fields are locked. This includes a
    `.env` copied from an older `.env.example`, which had the daily note
    folder, templates folder and link format lines set. Delete the lines you
    want to change in the app and run `docker compose up -d`.

## The activity log records them

Every change here is recorded in the [activity log](activity-log.md), with the
field, the old value and the new one: `settings.changed` for instance settings
and `vault.preferences_changed` for a vault's. They are recorded even when the
log is off. The **Activity log** switch governs note changes and the other
actions only.

## Over the API

| Route | Who | What it does |
|---|---|---|
| `GET /api/instance-settings` | Admin | The instance settings, each with its value, where it came from and whether it is locked. |
| `PUT /api/instance-settings` | Admin, a person | Changes them. `null` clears a saved value. A locked field is refused with 409 naming the variable. |
| `GET /api/vaults/{vault}/preferences` | Anyone who can use the vault | The vault's preferences, in the same shape. |
| `PUT /api/vaults/{vault}/preferences` | Maintainer, owner or admin, a person | Changes them, the same way. |

See the [REST API](../reference/rest-api.md) for the full shapes.

## Limits

- Cerebrum assumes one backend worker, as in the shipped image. With more, a
  change reaches the others only after a restart.
