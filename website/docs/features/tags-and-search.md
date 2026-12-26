# Tags and search

## Tags

Tags live in a note's frontmatter:

```markdown
---
tags: [reading/fiction, favourite]
---
```

A `/` nests tags: `reading/fiction` is inside `reading`. Tags ignore case.

To rename a tag, pick it on the [tag front page](tag-front-page.md) and select **Rename
tag**. It changes every note that has the tag, and the tags inside it: with `reading`
renamed to `books`, `reading/fiction` becomes `books/fiction`. If the new name is a tag
already, the two become one, and renaming it back does not separate them. A
[board](board.md) that names the old tag has to be changed by hand. You need write
access to the vault.

!!! note
    Tags written in a note's text, such as `#idea` in a sentence, are not read
    as tags. Only the frontmatter counts.

## Searching

The search box at the top of the sidebar searches note titles and text as you
type. A note matches when it has any of the words, and a word also matches
longer words that start with it: `garden sh` finds "garden shed" and
anything else about a garden. Notes with more of the words come first, and
a word in a note's title or its `description` (a frontmatter field) counts
for more than one in the text. Among equal matches the most recently updated
note comes first.

In a search of one or two words, and for a word such as `q3` in any search, the very word
counts for more than a longer one: `cat` ranks a note about a cat above one about a
category, and `room 3` ranks room 3 above room 30.

Put words in quotes to find them side by side, in that order: `"garden shed"`
finds notes with that phrase and not every note about a garden. Other forms of
the words count too, as in "garden sheds". An id such as `ABC-123` or `v0.8.0`
needs no quotes: the notes that hold it rank above those with only a part of
it.

When no note has any of the words, search tries the nearest words your notes do
have: `kuberntes` finds "Kubernetes", and the list says which words it used. It
allows one wrong letter in a word, two from eight letters on, and leaves words
in quotes or shorter than four letters alone.

Results are ranked by relevance. Clear the box to get the folder tree back.

## Search by meaning

When your instance has [search by meaning](../reference/configuration.md#search-by-meaning)
turned on, search also finds notes that say the same thing in other words or
in another language: `deploy fails` finds a note titled "Rilascio fallito in
produzione". A note found both ways, with all your words and close in
meaning, comes first. Notes that have only some of your words come after the
ones found by meaning.

A note saved a moment ago is found by its words at once and by its meaning a
few seconds later. After an upgrade, or when search by meaning is first turned
on, every note is read in the background; until that ends, notes not read yet
are found by their words only. If the embeddings service stops answering,
search goes back to words alone until it returns.

## Filtering by tag

Type `#` in the search box to see your tags, with how many notes carry each.

![Tag suggestions after typing #read](../assets/screenshots/tag-search.webp)

Pick one, or finish typing a tag and press space, and it becomes a chip. Then:

- with only tags, the folder tree shows just the notes that carry them, and
  this works offline;
- with tags and words, you get the ranked list of notes that carry the tags
  and contain the words.

| Query | Finds notes |
|---|---|
| `#reading` | Tagged `reading` or anything under it, such as `reading/fiction` |
| `#reading #favourite` | Carrying both tags |
| `#reading -#fiction` | Tagged `reading`, but not `fiction` |
| `#"two words"` | Tagged with a tag that contains a space |
| `bread #cooking` | Tagged `cooking` and containing "bread" |

`#work` doesn't match `workshop`. A `#` only starts a tag at the start of the
box or after a space, and a tag needs more than digits, so `issue #42` searches
for words.

This syntax, and the one below, work over the [REST API](../reference/rest-api.md) and in the
[MCP](../agents/mcp-tools.md) `search-notes` tool.

## Filtering by property

Any key in a note's frontmatter can be searched by. A note that starts with

```yaml
---
status: open
due: 2027-01-10
---
```

is found by `status:open`:

| Query | Finds notes |
|---|---|
| `status:open` | With that value, the whole of it; in a list, one of the items. Upper and lower case are the same |
| `status:"in progress"` | With a value that contains a space |
| `-status:done` | Without that value, notes without a `status` included |
| `due<2027-01-15` | With an earlier date; `<=`, `>` and `>=` work too, and for numbers |
| `owner:*`, `-owner:*` | With any owner, or with none |
| `budget #work status:open` | With the word, the tag and the value |

Write a key that contains a space with a `-`, as in `due-date:2027-01-15`, and one
inside another key with a dot, as in `project.name:shed`. A time counts on its day
in UTC.

`word:word` is a filter only when some note has that key. Otherwise it is searched
as words, so pasting an address or an error message still works. `title:` and
`description:` are always words: their text is searched anyway.
**Settings**, **Preferences** lists the keys in use, with how many notes have each: a key
that one note has is often a typo.

## Notes that another one replaced

When a decision or a procedure changes, write a new note and give the old one a
`superseded_by`:

```yaml
---
superseded_by: ops/deploys-2027.md
---
```

The old note stays, with its history and links. A search for words
lists it after all the others, marked *Replaced by*, and an assistant is told
which note to read instead. A search for only tags or properties keeps the order
by path. The value is shown as you write it: a path, a title or a `[[wikilink]]`.
`-superseded_by:*` leaves such notes out.

To browse by tag instead, see the [tag front page](tag-front-page.md).
