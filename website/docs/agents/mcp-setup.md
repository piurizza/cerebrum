# Connect an assistant

## 1. Create a token

In Cerebrum, open **Settings**, then under **Personal API tokens** give the
token a name, such as the assistant's, and choose **Generate new token**.
Copy it now: it's shown only once. It starts with `cbm_pat_`, or with `ro_`
when you ticked **Read-only**.

Create one token per assistant, so you can revoke one without the others.

- **An assistant that only reads:** tick **Read-only**. The token reads your
  notes and can't change anything; see
  [Read-only tokens](../running/agents-and-access.md#read-only-tokens).
- **An agent for a team:** an admin creates an agent account for it, with its
  own token, starting with `ag_`, and only the vaults it needs; see
  [Agents](../running/agents-and-access.md#agents).

## 2. Add Cerebrum to your assistant

The server address is your Cerebrum address followed by `/api/mcp/`, for
example `https://<machine>.<tailnet>.ts.net/api/mcp/`. It uses MCP's
streamable HTTP transport, and the token goes in an `Authorization` header as
`Bearer <token>`.

Cerebrum keeps no MCP sessions, so an assistant goes on working after the server
restarts or is upgraded.

=== "Claude Code"

    ```sh
    claude mcp add --transport http cerebrum "https://<your-address>/api/mcp/" \
      --header "Authorization: Bearer <token>"
    ```

=== "VS Code"

    In your user MCP configuration (**MCP: Open User Configuration**). VS Code
    asks for the token the first time and stores it, so it never sits in a
    file:

    ```json
    {
      "inputs": [
        {
          "type": "promptString",
          "id": "cerebrum-token",
          "description": "Cerebrum API token",
          "password": true
        }
      ],
      "servers": {
        "cerebrum": {
          "type": "http",
          "url": "https://<your-address>/api/mcp/",
          "headers": { "Authorization": "Bearer ${input:cerebrum-token}" }
        }
      }
    }
    ```

    Don't paste a token into a `.vscode/mcp.json` that you commit.

=== "Claude Desktop"

    Claude Desktop starts local MCP servers from its configuration file. Use
    the `mcp-remote` bridge, which needs Node.js, to reach Cerebrum. In
    `claude_desktop_config.json`:

    ```json
    {
      "mcpServers": {
        "cerebrum": {
          "command": "npx",
          "args": [
            "mcp-remote",
            "https://<your-address>/api/mcp/",
            "--header",
            "Authorization: Bearer ${CEREBRUM_TOKEN}"
          ],
          "env": { "CEREBRUM_TOKEN": "<token>" }
        }
      }
    }
    ```

=== "Other clients"

    Any client that supports MCP over streamable HTTP with a custom header
    works. Give it the address and the `Authorization: Bearer <token>`
    header; see the client's own documentation for where they go.

Configuration formats change between client versions; if one of these doesn't
match yours, check the client's documentation.

### For an agent that uses Cerebrum as its memory

Every session pays for the list of tools in tokens. An agent that only recalls and
saves notes needs five of them: add `?tools=memory` to the address.

```text
https://<your-address>/api/mcp/?tools=memory
```

It then sees `search-notes`, `get-note`, `create-note`, `append-to-note` and
`edit-note`, with shorter descriptions: about 500 tokens instead of 2,500. On a server with
[several vaults](../running/several-vaults.md) it also sees `list-vaults`, and with
[propose access](../features/proposals.md) the tools for its proposals.

This saves tokens and is not a limit on access. To keep an agent from changing
notes, use a [read-only token](../running/agents-and-access.md#read-only-tokens).

## 3. Try it

Ask the assistant something like "list my notes about the garden" or "add
'buy compost' to today's daily note". It should find Cerebrum's tools and use
them.

## Which link style assistants write

A vault's link style can change in **Settings** while an assistant is
connected, so the tools that write notes don't name it. Where the assistant
has `list-vaults`, they point it there: it reports each vault's current link
format, standard markdown links or `[[wikilinks]]`. On a server with one vault
and no way to add more, there is no `list-vaults`, and the tools describe both
forms and ask the assistant to follow the vault's other notes. Either form
works in every vault. See [Links](../features/links.md).

## Revoking access

Revoke a token in **Settings** and it stops working at once. Deactivating an
account revokes all its tokens. An admin can revoke any account's tokens
too.
