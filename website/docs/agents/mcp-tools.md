# Tools

Paths are relative to the vault root, such as `projects/garden-shed.md`. An agent that
only recalls and saves notes can do with
[five of these tools](mcp-setup.md#for-an-agent-that-uses-cerebrum-as-its-memory).

## Choosing a vault

On a server with [several vaults](../running/several-vaults.md), every tool
below takes an optional `vault` argument with a vault's name. Without it, the
tool uses the main vault. A vault the token's account can't use fails the same
way as one that doesn't exist.

| Tool | Arguments | What it does |
|---|---|---|
| `list-vaults` | none | The vaults the account can use: each one's name, whether it is the main vault, the account's role in it (`read`, `propose`, `write`, `maintainer` or `owner`), whether it is read-only, its link format as it is now, whether its folder is there, and how many of its notes [need repair](../features/notes-and-templates.md#notes-that-need-repair). A vault without its folder refuses writes. |

`list-vaults` appears only when the server has more than one vault, or when
`CEREBRUM_VAULTS_DIR` is set, so that vaults created later are found. With
`CEREBRUM_VAULTS_DIR` set, the `vault` argument is always there too. A vault
that is still indexing asks a search, listing, graph, backlinks or task tool
to try again shortly; reading a note by its path and writing still work. It lists
the vaults the token's account can use, as set under
[Vault access and agents](../running/agents-and-access.md): every vault for
an admin's token, and only its own for an
[agent account](../running/agents-and-access.md#agents) made for one vault.
With a read-only token, every role is `read`.

`role` is a level on the access ladder, lowest first: `read`, `propose`,
`write`, `maintainer`, `owner`. An admin's token shows `owner`, and an agent
never shows more than `write`. Compare against the ladder (at least `write`
means `write`, `maintainer` or `owner`), not `role == "write"`; before 0.8.0
the role was only `read` or `write`. A tool that needs `write` refuses a
caller whose role is `read`, and says which it is. With `propose`, the tools that
create, edit or delete a note [propose the change](../features/proposals.md) instead,
and the others refuse. Without
`list-vaults` (one vault), that refusal is where an assistant learns its
level. See [0.8.0](../upgrade/0.8.0.md).

## Reading

| Tool | Arguments | What it does |
|---|---|---|
| `list-notes` | `folder`, `changed_since`, `limit`, `cursor`, all optional | Notes by path, each with its path, title, tags, creation date and last update; see [Long lists](#long-lists). `folder` includes its subfolders. |
| `get-note` | `path`, and `section` and `max_chars`, both optional | The note's markdown as stored, frontmatter included. With `section`, only one part of it; see [Long notes](#long-notes). A second text block, `version: ...`, gives the note's version; it is not part of the note. When the note [needs repair](../features/notes-and-templates.md#notes-that-need-repair), a third block says why; `edit-note` or `update-note` can then correct it. A note longer than `max_chars` (100,000 characters unless given, at most 190,000) is cut; the second block then says so, and gives no version. |
| `search-notes` | `query`, `mode`, `folder` | Full-text search, and search by meaning when it is on for agents, with `#tag` filters; see below. Returns at most 10 notes, best first, each with its path, title, tags, last-updated date and `description` (empty ones left out), how well it matched and, for a [long note](#long-notes), the section to read. A title that only repeats the file's name is left out, and after the fifth hit of a search with words there is only the path, title and `superseded_by`. A note that is [due for review](../features/review.md) also has `review_due`, the day it was due. |
| `get-graph` | `path`, `depth`, both optional | How notes are linked, including links to notes that don't exist yet. With `path`, the notes up to `depth` links away from that one (default 1, at most 3), in either direction. Without it, the whole vault. At most 200 notes and 1,000 links: when more match, `truncated` says how many were left out and how to narrow. |
| `get-backlinks` | `path`, and `limit` and `cursor`, both optional | The notes that link to a note, by path; see [Long lists](#long-lists). |
| `list-tasks` | `status`, `days`, `tags`, `folder`, `text`, `limit`, all optional | Open tasks, or with `status` `done` the tasks ticked in the last `days` days (default 14). Each comes with its note's path, the task's line and its done date. `limit` is 100 unless given, at most 500, and `total` counts the tasks before it. |

### Long notes

Reading a long note whole costs an assistant many tokens, so it can read one section.
For a long note among the five best hits, `search-notes` gives the `section` where the words
of the query are. Passed to `get-note`, it gives the text from that heading to the next one
of its level.

`section` is a heading, in any case. When a note has the same heading twice, put the one
above it in front: `Walls > Notes`. A name the note doesn't have is refused with the
ones it has. Of a very long section, `get-note` gives the text above its first subsection,
and the names of the subsections.

A section comes without the note's version, because `update-note` replaces the whole
note. `edit-note` works after reading only a section.

### Long lists

`list-notes` and `get-backlinks` answer with `notes`, the `total` that match,
and `next_cursor`. `limit` sets how many notes come at once: 100 unless given,
at most 500. To get the next ones, repeat the call with `next_cursor` as
`cursor`; the last page has none. A note has no empty fields, and no title when
the file's name says the same. Notes added or deleted in between never
make a page skip or repeat another note.

`changed_since` takes a UTC time, such as `2026-12-01T08:00:00Z`, and keeps the
notes whose file is dated then or later. It answers "what changed since
yesterday?". Don't use it to keep a copy of the vault in step: it can't show
deleted notes, and a file that was restored or synced with an older date
doesn't count as changed. A note Cerebrum couldn't index is always included.

No reading tool answers with more than 200,000 characters. A longer answer
fails, and the message says which arguments make it shorter.

## Writing

These are hidden when the vault is [read-only](../features/read-only.md): an
assistant then sees only the reading tools. On a server with several vaults
they are hidden only when every vault is read-only; a write to a read-only
vault fails and writes nothing.

An assistant connected with a
[read-only token](../running/agents-and-access.md#read-only-tokens) still sees
them, and every call fails and writes nothing. So does a write to a vault the
account may only read.

| Tool | Arguments | What it does |
|---|---|---|
| `create-note` | `path`, `content` | Creates a note. Fails if one already exists at that path. When another note says nearly the same, the answer names it, so the assistant can keep one of the two. |
| `update-note` | `path`, `content`, `base_version` | Replaces an existing note's whole content, if it hasn't changed since `base_version`; see below. |
| `append-to-note` | `path`, `content` | Adds text at the end of an existing note, keeping the rest. |
| `edit-note` | `path`, `old_text`, `new_text` | Replaces one passage. `old_text` must appear exactly once, frontmatter included. |
| `delete-note` | `path`, `base_version` (optional) | Deletes a note and its images. They [stay in the trash](../features/notes-and-templates.md#deleting-a-note) for a while, and `move-note` from the path in the answer to the old path restores them. With `base_version`, only if the note hasn't changed since. Links to it stay, as unresolved links. |
| `move-note` | `path`, `new_path` | Renames a note or moves it to another folder, with its images. Links to it in other notes, and its own, are rewritten so they keep working; the answer says how many notes that changed. Fails if a note already exists at `new_path`. The title in the note's frontmatter stays as it is. |
| `add-task` | `text`, `date` (optional) | Adds a task at the end of that day's daily note, creating the note if needed. |
| `set-task-done` | `path`, `line`, `text`, `done`, `date` (optional) | Ticks a task, adding its done date, or unticks it. Changes only that line, and says whether it did: `changed` is false when the task was so already. |

Two more tools show only when the account has [propose access](../features/proposals.md)
to a vault:

| Tool | Arguments | What it does |
|---|---|---|
| `list-proposals` | `id` (optional) | What became of the changes the account proposed, with the reason for a rejected one. With `id`, that one's text. |
| `withdraw-proposal` | `id` | Takes back an open proposal. |

A second `edit-note` or `append-to-note` by such an account adds to its open proposal
for the note.

The four tools that change a note's content answer with a short confirmation,
not the note: the assistant just wrote it, so repeating it would only cost
tokens. Read it back with `get-note` if needed. `create-note` and `update-note`
add the note's new version. `append-to-note` and `edit-note` don't, because the
rest of the note may have changed since the assistant read it.

`append-to-note` and `edit-note` read and write the note in one step, so they
can't lose a change someone else saves at the same moment.

`update-note` replaces everything, so it needs `base_version`: the version
`get-note` returned, or the one `create-note` or `update-note` answered with.
After an append or an edit, the assistant reads the note again first. If the
note changed since, in Cerebrum or on disk, the call fails and writes nothing,
and the assistant is told to read the note again and reapply its change. `*` as `base_version` replaces whatever is there. It is
meant for an assistant told to overwrite, and for a file that isn't UTF-8
text, which `get-note` can't read.

## Tasks

The task tools write lines the same way the [Tasks page](../features/tasks.md)
does. `set-task-done` takes `path`, `line` and `text` exactly as `list-tasks`
returned them. If the note changed and that line no longer holds the task,
nothing is written and the assistant is told to list the tasks again.

`date` is a day written as `YYYY-MM-DD`. Without it, the tools use today in
the **Time zone** set in **Settings** (or by `CEREBRUM_TIMEZONE`), or in the
server's own zone when none is set (UTC in Docker); see
[Change settings in the app](../running/settings-in-the-app.md).
Set it so an assistant adding a task late in the evening doesn't file it under
tomorrow. A daily note created this way gets an English date heading, such as
"Monday, 26 October 2026".

## Search syntax

`search-notes` takes the same queries as the search box:

| Query | Finds notes |
|---|---|
| `garden shed` | Containing either word, or words starting with them; notes with both come first |
| `"garden shed"` | Containing the words side by side, in that order |
| `ABC-123` | Containing `ABC` or `123`; notes with the whole id rank higher |
| `#reading` | Tagged `reading`, or a tag under it such as `reading/fiction` |
| `#reading -#fiction` | Tagged `reading` but not `fiction` |
| `bread #cooking` | Tagged `cooking` and containing "bread" |
| `status:open due<2027-01-15` | With these [properties](../features/tags-and-search.md#filtering-by-property) in the frontmatter |

A note's `description` frontmatter counts like its title, and the first five hits
carry it, so an agent can pick the right note without opening several.
When it connects, the server tells the agent to search with a few distinctive
keywords, read the best hit with `get-note`, or only its `section` if it names one, and search again with other
words if the hits look off. With [search by meaning](../features/tags-and-search.md#search-by-meaning)
on, it is told that a short phrase in any language works too. A search by
meaning always returns the closest notes, even when none is about the query,
so the tool tells the agent to check the titles before relying on a hit.
An agent can pick `keyword`, `hybrid` or `meaning` for one search with `mode`,
and is told when meaning could not be used. Each of the first five hits has a `match` (`all` or
`some` of the words, or `meaning`) and a `score`.
`CEREBRUM_MCP_SEARCH_BY_MEANING=false` keeps `search-notes` keyword-only, with
the keyword instructions, unless the agent passes a `mode`. The web app and
`/api/search` still match by meaning: on recall tests, agents searching for
themselves did better with keywords, and a hook searching `/api/search` for them did better with meaning
([configuration](../reference/configuration.md#search-by-meaning)).
A hook that sends whole prompts can use
[`POST /api/recall`](../reference/rest-api.md#notes-for-a-whole-prompt), which
leaves out notes that don't answer the prompt.

More in [Tags and search](../features/tags-and-search.md).

## Timing

Reading tools answer from Cerebrum's index. A file changed on disk a moment
ago, outside Cerebrum, can take a second or two to show up. Changes made
through the tools themselves show up at once.
