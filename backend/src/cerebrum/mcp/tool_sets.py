"""The tools a client asked for in the address it connects to. Every session pays
for the tool list in tokens, and an agent that only uses the vault as its memory
needs a few of them."""

from __future__ import annotations

from collections.abc import Sequence

import mcp.types as mt
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool
from mcp import MCPError

from cerebrum.mcp.context import link_guidance_in
from cerebrum.mcp.proposal_tools import PROPOSAL_TOOLS

# `?tools=` in the address, and its only value.
_PARAMETER = "tools"
_MEMORY = "memory"

_PROPOSED_INSTEAD = "With propose access it proposes the change."
# What the memory tools are called, with a shorter description where the whole
# list's says more than such an agent needs, or names a tool it doesn't have.
_MEMORY_TOOLS: dict[str, str | None] = {
    # The first is there only on a server with several vaults, and the ones for
    # proposals only for a caller who can make them.
    "list-vaults": None,
    **dict.fromkeys(PROPOSAL_TOOLS),
    "search-notes": (
        "Find notes about a topic, then read one with get-note. Returns at most 10 "
        "hits, best first, without content: `path`, `title` if the file name "
        "differs, and for the first five `tags`, `updated`, `description` and, in a "
        "long note, the `section` to read. Quoted words must stand together; '#tag' "
        "and 'status:open' filter by tag and frontmatter key, '-' excludes."
    ),
    "get-note": (
        "Read a note, or with `section` only the part under that heading. Do that "
        "when a hit names one: whole notes can be long."
    ),
    "create-note": (
        "Create a note at a vault-relative path such as 'projects/cerebrum.md'. "
        f"Fails if one is there: use append-to-note or edit-note. {_PROPOSED_INSTEAD}"
    ),
    "append-to-note": (
        f"Add markdown at the end of an existing note. {_PROPOSED_INSTEAD}"
    ),
    "edit-note": (
        "Replace `old_text`, which must appear exactly once in the note, as get-note "
        f"returns it, with `new_text`. {_PROPOSED_INSTEAD}"
    ),
}
# Said about search when it also matches by meaning.
_BY_MEANING = (
    " It matches by meaning too: the closest notes come back even when none is "
    "about the topic, so check a hit whose `match` is 'meaning'."
)
# Arguments a memory agent can do without. They still work.
_LEFT_OUT = ("max_chars", "mode")


class ToolSets(Middleware):
    """List only the tools that the address asks for. This is about tokens, not
    about access: a call of another tool is answered as ever."""

    def __init__(self, by_meaning: bool) -> None:
        self._descriptions = dict(_MEMORY_TOOLS)
        if by_meaning:
            self._descriptions["search-notes"] = (
                f"{_MEMORY_TOOLS['search-notes']}{_BY_MEANING}"
            )

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        wanted = _asked_for()
        tools = await call_next(context)
        if not wanted:
            return tools
        if wanted != _MEMORY:
            # Not the whole list: the client would pay for it and not know. An
            # error of the protocol, as another one reaches newer clients only
            # as "Internal server error".
            raise MCPError(
                code=mt.INVALID_PARAMS,
                message=f"There is no tool set {wanted[:50]!r}: use "
                f"{_PARAMETER}={_MEMORY}, or leave it out for every tool",
            )
        return [
            _shortened(tool, self._descriptions[tool.name])
            for tool in tools
            if tool.name in self._descriptions
        ]


def _asked_for() -> str:
    try:
        return get_http_request().query_params.get(_PARAMETER, "")
    except RuntimeError:  # no request over HTTP, as in most tests
        return ""


def _shortened(tool: Tool, description: str | None) -> Tool:
    if description is None:
        return tool
    # Said once: the other tools that write follow it as well.
    if tool.name == "create-note":
        description = f"{description} {link_guidance_in(tool)}"
    parameters = dict(tool.parameters)
    parameters["properties"] = {
        name: about
        for name, about in parameters.get("properties", {}).items()
        if name not in _LEFT_OUT
    }
    return tool.model_copy(
        update={"description": description, "parameters": parameters}
    )
