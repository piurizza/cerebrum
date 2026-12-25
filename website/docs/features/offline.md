# Offline use

Once you've signed in over HTTPS, Cerebrum keeps a copy of your vault in the
browser or the phone app. If the server can't be reached, you can still open
and read every note, with a banner that says how old the copy is.

![A note opened offline on a phone](../assets/screenshots/phone-offline.webp){ width="320" }

- The copy refreshes each time you open Cerebrum with a connection.
- On a server with [several vaults](../running/several-vaults.md), every vault
  you can see is copied, each with its own last-synced time. A vault you can
  no longer see is deleted from the device at the next sync with a
  connection.
- **Log out** deletes the copy from that device, and any text you hadn't saved.
- Offline, you can read notes, browse the folder tree, filter by
  [tag](tags-and-search.md#filtering-by-tag) and see the [task](tasks.md)
  lists. Searching for words needs the server.
- You can't edit offline: **Edit**, **Rename**, **Delete**, **+ New note**
  and adding or ticking tasks are disabled until the server is back.
- Mermaid diagrams show offline only if you've viewed a diagram online
  before.

Offline use needs a secure address: HTTPS, or `localhost` on the server itself.
See [HTTPS](../running/https.md).

Cerebrum is one server that every device reaches. There is no offline editing
and no sync between devices' copies: that's a deliberate choice that keeps
your notes in one place.
