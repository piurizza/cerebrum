"""Where a propose account's create, edit and delete leave the direct-write
path (R6). Merge requests do not exist yet, so each such path ends in a
clear refusal; the paths below are the seams that open a request instead.

The seams, one per path:
- REST: `api/notes.py`'s `put_note` and `delete_note_endpoint`, at their
  `at_least(access.role, "write")` branch, call `api/deps.py`'s
  `refuse_proposal`.
- MCP: `mcp/notes_tools.py`'s create-note, update-note, append-to-note,
  edit-note and delete-note, at their `at_least(access.role, "write")`
  branch, call `mcp/context.py`'s `refuse_proposal`.

What keeps the level out of sight until then, to undo with it: the refusal
to give it (`accounts/vault_access.py`'s `check_can_be_given`), `read_only` in
`api/vaults.py` and `api/vault_settings.py`, and in the web app
`useVaultReadOnly` and the role lists of `VaultAccessSection.tsx`.
"""

from __future__ import annotations

# What a client is told when a propose account's change reaches the seam.
PROPOSALS_NOT_AVAILABLE = "Proposing changes is not available yet, so nothing was saved"
