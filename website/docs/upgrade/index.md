# Upgrade notes

One page per release, newest first. Each lists what changed for you and any
step to take before or after upgrading. Read every page between your version
and the one you're moving to. How to upgrade is in
[Upgrade](../install/upgrade.md).

| Release | Action needed |
|---|---|
| [1.1.0](1.1.0.md) | None. |
| [1.0.2](1.0.2.md) | None. On a Mac or Windows, or with search by meaning on, upgrade soon. |
| [1.0.1](1.0.1.md) | None. |
| [1.0.0](1.0.0.md) | Be on 0.9 or 0.10. Docker Compose must be 2.21 or newer. Check the disk and the memory. A hand install needs a database password in `.env`. A backup that copies only the folders misses the accounts from now on. |
| [0.10.1](0.10.1.md) | None. |
| [0.10.0](0.10.0.md) | Nothing, unless a script of your own speaks MCP over HTTP or reads what its tools list. |
| [0.9.0](0.9.0.md) | Check `.env` for settings that now lock their app fields, and `CEREBRUM_MAIN_VAULT_ACCESS`, which now beats the default saved in the app. Running the frontend image outside Compose: check `CEREBRUM_BACKEND_ADDRESS`. Scripts that call the MCP `update-note` tool must pass `base_version`. Check scripts that read what the note tools answer. |
| [0.8.0](0.8.0.md) | Back up the accounts database. Check agents and any client that reads `role`. Search indexes rebuild once, in the background. |
| [0.7.1](0.7.1.md) | Only if your notes show images from other sites. |
| [0.7.0](0.7.0.md) | None. Read it before going back to 0.6.0. |
| [0.6.0](0.6.0.md) | None. |
| [0.5.0](0.5.0.md) | Check for notes in folders whose name starts with a dot. |
| [0.4.0](0.4.0.md) | None. |
| [0.3.0](0.3.0.md) | Check the ports and who can reach them. |
| [0.2.0](0.2.0.md) | None. |
| [0.1.0](0.1.0.md) | First release. |

The full list of changes is in the
[changelog](https://github.com/piurizza/cerebrum/blob/main/CHANGELOG.md).
