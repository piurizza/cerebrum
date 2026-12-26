# Board

A checkbox is enough for most [tasks](tasks.md). One that needs a status, an owner or
a due date can be a note of its own, and the **Board** shows those notes in columns:
**todo**, **doing** and **done**. Open it from **Board** in the sidebar or,
on a phone, in the bar at the bottom.

## A task note

A task note is an ordinary note with `type: task` in its frontmatter:

```yaml
---
type: task
status: todo
assignee: ann
due: 2027-01-15
priority: 1
blocked_by: [order-parts.md]
---
```

Only `type` is needed. Its text is for anything else about the task, and links,
history and search work as for every note.

**New task** at the top of the board makes such a note in the `tasks` folder, in the
first column.

## Moving a card

Drag it to another column, or choose the column in the list on the card and press
**Move**, which also works with a keyboard and on a phone, where you swipe from column
to column. That changes `status` in
the note, and its `updated` date. **Take it** puts your username in `assignee`, on a card that has none.

If someone changed the note since you loaded the board, your move isn't made. Cerebrum
says so and shows the card as it is now, so two people can't both take one task.

A card shows when the task is due, its priority, who has it and what it waits for. A date
that is past stands out, except in **done**. In a column the card with the earliest `due`
is first. Notes with a status that has no
column get one of their own, after the others. Notes without a status are in **None**.
Notes in the [templates](notes-and-templates.md#templates) folder are left out.

You need write access to move cards. With read or propose access, or offline, the
board can only be looked at; it isn't kept for offline use.

## A board of your own

A note with `type: board` describes another board:

```yaml
---
title: Website
type: board
query: "type:task project:website -assignee:*"
group_by: stage
columns: [idea, design, live]
---
```

- `query` is a [search](tags-and-search.md): properties, tags and words. A note must match
  all of it. Without it, the board has every task note.
- `group_by` is the property the columns stand for, `status` if left out.
- `columns` are its values in the order you want them.

Such boards are in the list at the top of the page. A task added there gets the
`key:value` properties and the tags the query asks for. Words, `key:*`, dates to compare
and what a query leaves out with `-` aren't filled in: when the new task doesn't fit the
board, the page says so and links the note.

A board can't be grouped by `tags`, `created` or `updated`.

## For scripts and assistants

`GET /api/board` returns the columns and cards, with `path` for a board of your own. Move
a card with
[`PATCH /api/notes/{path}/properties`](review.md#for-scripts) and the `version` of the
card. An assistant finds free tasks with a search such as
`type:task status:todo -assignee:*` and takes one by changing the note with the version it
read; see [MCP tools](../agents/mcp-tools.md).

## Known limits

- A column shows its first 100 cards.
- Cards can't be put in an order by hand, and nothing repeats or reminds.
- A note with several values for the column's property can't be moved here, as that
  would drop the others.
- At most 50 columns are made for values that aren't in `columns`.
- `blocked_by` is only shown; it doesn't stop a move.
