# Agents (MCP)

Cerebrum has a built-in [MCP](https://modelcontextprotocol.io) server, so AI
assistants that speak MCP, such as Claude, can read, search and write your
notes. It lives at `/api/mcp/` on the same address as the web app; there is no
separate port.

An assistant connects with a personal API token, which you create and revoke
in **Settings**. It sees exactly what your account sees, and with a
read-only token it can't change anything. For an agent that works for a team,
an admin creates an agent account with only the vaults it needs; see
[Vault access and agents](../running/agents-and-access.md).

- [Connect an assistant](mcp-setup.md): create a token and add Cerebrum to
  Claude Code, Claude Desktop, VS Code and others.
- [Tools](mcp-tools.md): the ten tools, what each does, and which ones a
  read-only vault hides.

Use HTTPS whenever an assistant reaches Cerebrum over a network, so the token
isn't sent in plain text; see [HTTPS](../running/https.md).
