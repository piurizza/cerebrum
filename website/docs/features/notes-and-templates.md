# Notes and templates

![A note with an embedded image](../assets/screenshots/note-with-image.webp)

## Reading and writing

A note opens as a rendered preview. Choose **Edit** to change it, then
**Save**, or press ++ctrl+s++ (++cmd+s++ on a Mac) from anywhere on the page.
"Unsaved changes" under the editor tells you when there is something to save.
Until you do, your text is also kept in this browser: if the tab closes or the
computer stops, it is back when you open the note again. It goes when you save or
discard it, or log out.

If the note was changed somewhere else while you were editing, on another
device or by an assistant, saving keeps both: changes to other lines are
merged in. When both touched the same lines, Cerebrum shows the differences and asks. **Reload** opens
the note as it is now and leaves your text on screen to copy; **Keep mine**
saves your version over it. A note that you have open tells you when it was changed
or deleted somewhere else, within half a minute.

The preview understands standard markdown with tables, task lists and
strikethrough, plus:

- links to other notes, which open inside Cerebrum (see [Links](links.md));
- images, scaled to fit the page;
- ` ```mermaid ` code blocks, drawn as diagrams. A diagram with a mistake shows
  the error and its source.

What else can be done with a note is in the **⋯** menu beside **Edit**: rename it, see
its history, copy its path or delete it. **Zen mode**, in the same menu on a computer,
hides everything but the note. The sun or moon button at the foot of the sidebar
switches between a light and a dark theme.

## Creating a note

Choose **+ New note**. Pick a folder, or create one, and type a file name. If
the vault has [templates](#templates), Cerebrum then asks which one to start
from. The new note opens; choose **Edit** to write in it.

## Notes that need repair

The block between `---` lines at the top of a note must be valid YAML. A file
edited outside Cerebrum can break it, most often with an unquoted colon, as in
`description: one: two`. Cerebrum then treats the note like this:

- it is listed under its file name, without tags or dates, and search finds it
  by its text;
- it opens as usual, with what is wrong shown above it. Correct the block in
  **Edit** and save;
- a save, a rename, a move or ticking a task is refused while the block is still
  broken.

A file that isn't UTF-8 text is listed too, and search finds the words it can
make out, but the file doesn't open: convert it with another editor. A new file
the server has no permission to read is in no list or search; one it could read
before stays there as it was. A file whose name isn't UTF-8 is in none either.

Whoever maintains a vault sees all three under **Settings**, **Preferences**,
**Notes that need repair**, each with the reason. The list goes away once they
are repaired. The server also logs each one, once.

## Deleting a note

A deleted note, with its images, goes to `.trash/` in the vault and stays there
for 30 days. It is in no list and no search, and links to it show as unresolved.
Restoring it puts back the same file, images included, and the links work again.

**Settings**, **Trash** lists the deleted notes of every vault you may write to.
There you restore one, or delete it for good at once, for example after a
password was pasted into it. The API has the same as `GET /api/trash`,
`POST /api/trash/restore` and `DELETE /api/trash/{path}`. All of this needs write
access to the vault, and so does reading a deleted note. An assistant can restore a note it
deleted: `delete-note` answers with the path, and `move-note` takes it back.
Without either, move the file back by hand: the folder in `.trash/` is the time
of the delete, and the path inside it is the note's own.

A note can't be restored while another one has its path. Rename that one first.

`CEREBRUM_TRASH_RETENTION_DAYS` changes the 30 days. `0` turns the trash off, and
a delete is final; notes already in the trash then stay until you remove them.
With [note history](../running/note-history.md) on, the text of a deleted note stays
in the history all the same, also after you delete it for good.
Files that another program keeps in `.trash/` are left alone.

## Images and files

While editing, paste a file, drop it on the text, or choose **Attach a file**.
Cerebrum uploads it and inserts the link:

- An **image** (PNG, JPEG, GIF or WebP) shows in the note.
- A **PDF, Word, Excel, PowerPoint or CSV file** is a link that downloads it. The
  link's text is the file's name, and the download is saved under it.

Nothing else can be attached, and the file has to be what its name says. Search and
assistants don't read what is inside a file.

The file is saved next to the note in a folder named `<note name>.attachments/`,
so `garden-shed.md` keeps its files in `garden-shed.attachments/`. The folder
moves with the note and is deleted with it. A file you put there yourself can be
linked too.

A file is limited to 10 MB. To change the limit, set
`MAX_ATTACHMENT_SIZE_BYTES`; in Docker the bundled web server follows it.

## Renaming, moving and deleting

These are in the **⋯** menu of a note, except for folders:

- **Rename** changes a note's title, its file name, its folder, or all three.
  Every link to it in other notes is updated, and its attached files move with it.
- **Rename folder**, the pencil beside a folder in the list, renames it or, with
  another path, moves it. Everything in it goes along and links are updated as for a
  single note, but not those to files that aren't notes. When a folder is at the new
  path already, the app asks whether to move the notes into it. A note whose front matter can't be read
  stays behind, and the app names it. In a large vault it takes a while: about 15
  seconds for 100 notes in a vault of 4,000. When the folder is the one for daily notes
  or templates, change that setting too.
- **Copy path** copies the note's path, for linking from elsewhere.
- **Delete** asks once, then removes the note and its attached files. Links to it in
  other notes stay, shown as unresolved.

## Templates

A template is an ordinary note in the `templates` folder. When you create a
note, Cerebrum offers the templates that apply, and the new note starts with a
copy of the template's text and frontmatter, apart from its title and creation
date.

![Choosing a template for a new note](../assets/screenshots/template-picker.webp)

- A template directly in `templates/` is offered for every new note.
- A template in a subfolder, such as `templates/recipes/`, is offered first
  for notes created in a folder with the same name, and after the others
  elsewhere.
- With no templates, **+ New note** just creates an empty note.

The folder is the vault's **Templates folder** (default `templates`), set in
**Settings** on the **Preferences** tab or by `CEREBRUM_TEMPLATES_FOLDER`. If
you already have an unrelated folder with that name, choose another one before
you start: every note in it becomes a template. See
[Change settings in the app](../running/settings-in-the-app.md).

In a template, these are filled in for the new note:

| Placeholder | Becomes |
|---|---|
| `{{title}}` | The name of the new note |
| `{{date}}` | Today, such as `2026-10-26` |
| `{{time}}` | The time, such as `08:04` |
| `{{date:D MMMM YYYY}}` | Today or the time in a [format](#date-formats), after `date:` or `time:` |

They use your device's date, time and language, and work in the properties too; there,
put quotes around it, such as `"{{title}}"`: a value can't start with a brace, and
`10:04` without quotes is read as a number.
Other text in braces stays as it is.

### Date formats

| Write | For | Example |
|---|---|---|
| `YYYY`, `YY` | Year | `2026`, `26` |
| `MMMM`, `MMM` | Month by name | `October`, `Oct` |
| `MM`, `M` | Month | `10` |
| `dddd`, `ddd` | Day of the week | `Monday`, `Mon` |
| `DD`, `D` | Day | `05`, `5` |
| `HH`, `mm` | Hour and minute | `08`, `04` |

Other words stay: `Log of D MMMM` becomes "Log of 26 October". Text in square brackets
always stays, without the brackets: `YYYY-MM-DD[T]HH:mm`.

## Known limits

- Templates are normal notes, so they also show up in search, tags and the
  graph. Their checkboxes are left out of [Tasks](tasks.md).
