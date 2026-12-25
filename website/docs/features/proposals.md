# Proposals

Someone with **Propose** access to a vault reads it like everybody else. What they
change waits until someone with write access accepts it. It suits a colleague who
should check with you first, or an assistant you don't want to let loose on the notes.

Give the level in **Settings** as any other: see
[who can do what](../running/agents-and-access.md).

## Propose a change

Write, edit or delete a note as usual. The button says **Propose**, and the note
stays as it is. The **Proposals** page lists what you proposed and what became of it.

- You have one open proposal for a note. Proposing again replaces it, and on its page
  you can still edit or withdraw it.
- Renaming, ticking a task and adding an image can't be proposed: they need write
  access.

An assistant with this access uses its usual tools for writing. They answer that the
change was proposed, and two more tools show it its proposals and take one back.

## Accept or reject one

While something waits, **Proposals** in the sidebar says how many. A proposal's page
shows the lines that would go and those that would come.

- **Accept** saves it. The note's [history](../running/note-history.md) names the
  person who proposed it.
- **Edit the text** changes it before you accept.
- **Reject** asks for a reason, which its author reads.

If the note changed since the proposal was made, both changes are put together. When
they are in the same lines, you do that by hand first. If its author changes the
proposal while you read it, you are told to look again, and a text you edited is kept.

A decided proposal stays listed for 90 days. One account can have at most 200 open in
a vault.

Proposals are kept in the accounts database and not in the vault, so nothing that
reads the vault's files sees them.

## For scripts

With propose access, `PUT` and `DELETE /api/notes/{path}` answer 202 with the
proposal instead of the note. `GET /api/proposals` lists them, and
`GET /api/proposals/{id}` gives one with the text it was made from and the note's text
now. To accept one, send what you read back:

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"revision": 1, "version": "CURRENT_VERSION"}' \
  https://notes.example.com/api/proposals/7/accept
```

409 means that the proposal changed, 412 that the note did. The
[REST API](../reference/rest-api.md) has the rest.
