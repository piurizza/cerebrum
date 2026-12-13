# Daily notes

**Today** opens today's note, creating it if it doesn't exist yet. A new daily
note starts with the full date as its heading; an existing one is never
overwritten.

![A daily note with tasks and a link](../assets/screenshots/daily-note.webp)

Daily notes are named by date, `daily/2026-10-26.md`, so they sort in order in
the folder tree. "Today" is your device's calendar day, not the server's, so
it's right even when the server is in another time zone.

The folder is the vault's **Daily note folder** (default `daily`). An admin, or
the vault's maintainer or owner, changes it in **Settings**, on the
**Preferences** tab, with no restart. It can instead be set on the server by
`CEREBRUM_DAILY_NOTE_FOLDER`, which locks it in the app. See
[Change settings in the app](../running/settings-in-the-app.md).

Daily notes work well with [tasks](tasks.md): checkboxes you write in them show
up in the task list until you tick them off.
