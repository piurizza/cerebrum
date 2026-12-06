# Read-only vault

A server can run Cerebrum over a vault it must never change, such as a git
repository another tool keeps up to date. Everyone can still read, search and
browse it.

![A note in a read-only vault, with the banner and no edit controls](../assets/screenshots/read-only.webp)

What you see:

- a "This vault is read-only" banner;
- no **Today**, **+ New note**, **Edit**, **Rename** or **Delete**, and no
  way to add or tick tasks;
- search, tags, the graph, tasks and backlinks work as usual;
- your account, password and API tokens work as usual.

AI assistants connected over MCP get only the reading tools, or, on a server
with [several vaults](../running/several-vaults.md), have their writes to
this vault refused.

To set it up, see
[Read-only vault and a second instance](../running/read-only-and-second-instance.md).
