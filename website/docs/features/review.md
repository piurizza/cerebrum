# Review

Notes about how things are done go out of date without anyone noticing. The
**Review** page lists the ones to read again.

## Due for review

A note says itself when it wants reading, in its frontmatter:

```yaml
---
reviewed: 2026-12-01
---
```

It is due the vault's review period after that day. For a day of its own, use
`review_by`:

```yaml
---
review_by: 2027-01-15
---
```

After reading the note, press **Reviewed**. It sets `reviewed` to today, and an
older `review_by` no longer counts. It covers the note as it is at that moment,
also a change someone made after you opened it.

## Not changed for a long time

With a review period, the page also lists the notes that have neither key and
have not changed for that long, the oldest first. Daily notes and templates are
left out. Notes that [another one replaced](tags-and-search.md#notes-that-another-one-replaced)
are in neither list.

The age is the note's `updated`, or the date of the file when it has none.

## What assistants see

A note in one of the lists comes with `review_due`, the day it was due, when an
assistant finds it with `search-notes` or a hook with
[`POST /api/recall`](../reference/rest-api.md#notes-for-a-whole-prompt). So it knows
that the note may be out of date.

## Setting the review period

A vault has no review period at first. Its maintainers and owners, and
admins, set it at the top of the page, for example 180 days. Empty turns it off.
See [who can do what](../running/agents-and-access.md).

## For scripts

`GET /api/reviews` returns both lists, and
`PATCH /api/notes/{path}/properties` sets single frontmatter keys:

```sh
curl -X PATCH -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"set": {"status": "done", "assignee": null}, "base_version": "VERSION"}' \
  https://notes.example.com/api/notes/plan.md/properties
```

`null` removes a key, and the rest of the note stays as it is. Only a key that
can't be changed alone, such as one that is there twice, has the whole block
written anew, which drops its comments. `base_version` is
the note's `version` when you read it: when two people change the note at once,
one gets 412 and has to read it again.
