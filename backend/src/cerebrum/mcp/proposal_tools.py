from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from cerebrum.accounts.vault_access import at_least
from cerebrum.mcp.context import (
    VaultArg,
    get_auth_db,
    record_mcp_activity,
    require_caller,
    resolve_vault_access,
)
from cerebrum.proposals import Proposal, ProposalError, VaultProposals
from cerebrum.read_log import record_read
from cerebrum.vaults import VaultAccess

PROPOSAL_TOOLS = ("list-proposals", "withdraw-proposal")

# Of the decided ones, the newest: enough to learn what came of a proposal.
_MOST_DECIDED = 20


def _own_or_reviewed(
    app: FastAPI, access: VaultAccess
) -> tuple[VaultProposals, int, bool]:
    return (
        VaultProposals(get_auth_db(app), access.runtime.config),
        int(require_caller().user_id),
        at_least(access.role, "write"),
    )


def _brief(proposal: Proposal) -> dict[str, Any]:
    told = proposal.model_dump(
        mode="json", include={"id", "path", "kind", "state", "author", "updated_at"}
    )
    if proposal.reason is not None:
        told["reason"] = proposal.reason
    return told


def register_proposal_tools(mcp: FastMCP, app: FastAPI) -> None:
    @mcp.tool(
        name="list-proposals",
        output_schema=None,
        description=(
            "Call this to see what became of changes proposed with propose "
            "access: your own, or everyone's if you can write. With `id`, that "
            "one's text."
        ),
        annotations={"readOnlyHint": True, "idempotentHint": True},
    )
    def list_proposals(
        id: int | None = None,  # noqa: A002  # pylint: disable=redefined-builtin
        vault: VaultArg = None,
    ) -> dict[str, Any]:
        access = resolve_vault_access(app, vault, "read")
        store, user_id, may_review = _own_or_reviewed(app, access)
        author = None if may_review else user_id
        if id is not None:
            try:
                found = store.get(id)
            except ProposalError as exc:
                raise ToolError(str(exc)) from exc
            if author not in (None, found.author_id):
                raise ToolError("There is no such proposal")
            record_read(
                get_auth_db(app),
                require_caller(),
                "mcp",
                access.runtime,
                found.path,
                {"proposal": found.id},
            )
            return {**_brief(found), "text": found.text}
        still_open, total = store.listed(author=author, is_open=True, limit=100)
        decided, _ = store.listed(author=author, is_open=False, limit=_MOST_DECIDED)
        return {
            "open": [_brief(one) for one in still_open],
            "open_total": total,
            "decided": [_brief(one) for one in decided],
        }

    @mcp.tool(
        name="withdraw-proposal",
        output_schema=None,
        description="Call this to take back a change you proposed.",
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def withdraw_proposal(
        id: int,  # noqa: A002  # pylint: disable=redefined-builtin
        vault: VaultArg = None,
    ) -> str:
        access = resolve_vault_access(app, vault, "propose")
        store, user_id, _ = _own_or_reviewed(app, access)
        try:
            if store.get(id).author_id != user_id:
                raise ToolError("There is no such proposal of yours")
            taken = store.withdraw(id)
        except ProposalError as exc:
            raise ToolError(str(exc)) from exc
        record_mcp_activity(
            app, access.runtime, "withdraw-proposal", taken.path, {"proposal": id}
        )
        return f"Withdrew proposal {id} for '{taken.path}'"
