from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from typing import Annotated, cast

import mcp.types as mt
import psycopg
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastmcp.exceptions import NotFoundError, ToolError, ValidationError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from pydantic import Field

from cerebrum.activity import record_activity
from cerebrum.auth import Caller
from cerebrum.auth_db import NO_DATABASE, AccountsStore
from cerebrum.history import recorder as history
from cerebrum.index.paging import InvalidCursorError
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.read_only import (
    VaultFolderMissingError,
    VaultReadOnlyError,
    WriteAccessRequiredError,
)
from cerebrum.settings import LinkFormat, VaultConfig, get_settings
from cerebrum.vaults import (
    AccessNeeded,
    VaultAccess,
    VaultFailedToStartError,
    VaultNotFoundError,
    VaultRuntime,
    access_vault,
    caller_role,
)

logger = logging.getLogger(__name__)

# The most text one tool answer holds, in characters: about 50,000 tokens. A
# list's own limits keep it far below; this catches what they can't, such as
# 500 very long tasks.
MAX_ANSWER_CHARS = 200_000

_WAIT_FOR_INDEX_SECONDS = 2.0
# Each holds one of the threads that all requests share.
_waiting = threading.BoundedSemaphore(8)

# The tools that read, with what makes each one's answer smaller. Only these
# are held to the limit: a write that answered at length has still been made,
# so it must not be reported as failed.
_HOW_TO_NARROW = {
    "list-notes": "a lower `limit`, or a `folder`",
    "get-note": "a lower `max_chars`",
    "search-notes": "other words",
    "get-graph": "`path`, with a lower `depth`",
    "get-backlinks": "a lower `limit`",
    "list-proposals": "one `id`",
    "list-tasks": "a lower `limit`, or `folder`, `tags` or `text`",
}

# Said in the tools an account with propose access can't use.
NEEDS_WRITE = "Needs write access: propose is not enough."

INDEX_LAG_WARNING = "Reads the index, which can lag a just-made write."

# The `vault` argument every vault-scoped tool takes, described for a
# server with several vaults. With one, `OneVaultServer` leaves it out of the
# listed tools.
VaultArg = Annotated[
    str | None,
    Field(description="Vault name from list-vaults; omit for the main vault."),
]

# How many entries a list tool gives at once. Bounded, not clamped: a caller
# that asks for more is told, instead of taking a cut list for all of it.
PageLimit = Annotated[int, Field(ge=1, le=500)]
CursorArg = Annotated[str | None, Field(description="next_cursor of the previous page")]

# What the note-writing tools tell an assistant about links. The link format
# can be changed in the app while the server runs, but a tool's description is
# fixed when it is registered, so it never names a format there: with several
# vaults it points to list-vaults, which reports each vault's live one, and
# with one vault `OneVaultServer` puts in the live one when the tools are
# listed.
_MIXED_LINK_GUIDANCE = (
    "Link notes in the form the vault prefers (link_format in list-vaults). "
    "'markdown': a path relative to this note, e.g. [Text](other-note.md), "
    "a space as %20. 'wikilink': [[file-name]] or [[file-name|Text]], by "
    "file name, not title. Either works in every vault."
)
# A server with one vault and no way to add more offers no list-vaults: its
# descriptions hold this mark, swapped for the vault's format on each listing.
_LIVE_LINK_GUIDANCE = "{link guidance}"
_LINK_GUIDANCE: dict[LinkFormat, str] = {
    "markdown": (
        "Link notes with markdown links relative to this note, e.g. "
        "[Text](other-note.md), a space as %20. [[wikilinks]] also work."
    ),
    "wikilink": (
        "Link notes with wikilinks by file name, not title: [[file-name]] "
        "or [[file-name|Text]] (add a folder only if two notes share a "
        "name). Markdown links to a .md path also work."
    ),
}


def get_auth_db(app: FastAPI) -> AccountsStore:
    """The accounts database (`app.state.auth_db`), reached through
    closure capture (KTD8): FastMCP tool functions and its token verifier
    are plain callables, not FastAPI endpoints, so they have no access to
    `Depends()`-injected values the way REST routes do via `api/deps.py`."""
    return cast(AccountsStore, app.state.auth_db)


def current_caller() -> Caller | None:
    """Who the current MCP call is made as: the `Caller`
    `SharedFunctionTokenVerifier` put in the verified bearer token (the
    account as its subject, the API token's id and limits as claims), never
    anything the caller passes as a tool argument. `None` outside an
    authenticated request. FastMCP runs the sync tools in a
    worker thread, and the token still reaches them there
    (`test_mcp_auth.py` proves it over the mounted HTTP app)."""
    token = get_access_token()
    if token is None:
        return None
    vaults = token.claims.get("vaults")
    return Caller(
        user_id=token.client_id,
        vaults=None if vaults is None else frozenset(vaults),
        expires=bool(token.claims.get("expires", False)),
        token_id=token.claims.get("token_id"),
        read_only=bool(token.claims.get("read_only", False)),
    )


def require_caller() -> Caller:
    """The caller (`current_caller`), or a refusal without one."""
    caller = current_caller()
    if caller is None:
        raise ToolError("Not authenticated")
    return caller


def record_mcp_activity(
    app: FastAPI,
    runtime: VaultRuntime,
    action: str,
    path: str,
    detail: dict[str, object] | None = None,
) -> None:
    """Log a write tool's change, once it has succeeded (R10)."""
    record_activity(
        get_auth_db(app),
        require_caller(),
        "mcp",
        runtime.config.name,
        action,
        path,
        detail,
    )


def vault_set_can_change() -> bool:
    """Whether vaults can appear while the server runs: the base folder
    (`CEREBRUM_VAULTS_DIR`) is set. The tools are then offered for the
    vaults there may be, not the ones there are (KTD14)."""
    return get_settings().cerebrum_vaults_dir is not None


def resolve_vault(
    app: FastAPI,
    name: str | None,
    need: AccessNeeded,
    *,
    indexed: bool = False,
) -> VaultRuntime:
    """The vault a tool call addresses, after checking the caller may use
    it the way `need` asks: `resolve_vault_access`, without the caller's
    level. For a tool that needs `read` or `write` and never branches on
    what the caller is."""
    return resolve_vault_access(app, name, need, indexed=indexed).runtime


def resolve_vault_access(
    app: FastAPI,
    name: str | None,
    need: AccessNeeded,
    *,
    indexed: bool = False,
) -> VaultAccess:
    """The vault a tool call addresses -- `name`, or the main vault when
    it is left out -- and what the caller may do there, after checking the
    caller may use it the way `need` asks: `read`; `propose` for a create,
    edit or delete, which a propose account is routed on (the tool
    branches on `access.role` and proposes it); `write` for
    what needs a direct write. The MCP counterpart of `api/deps.py`'s
    `get_vault_access`: both ask `access_vault`, which asks `vault_role`,
    the one access rule, and map its refusals to their own answers.

    An unknown vault and one the caller may not use fail with the same
    message, so an account learns no names of vaults it can't use. A
    write to a read-only vault, with a read-only token, or to an extra
    vault whose folder is missing or whose index failed to start, is
    refused. Access is checked first, so a read-only token's refusal
    never confirms a vault the account cannot use.

    `indexed` is for the tools that answer from the search index: they
    wait a moment for a vault that is still building its first index, then
    refuse it with a retry message (R16), after access is checked so the
    message never names a vault the caller cannot use. Reading a note by
    path and writing do not need the index."""
    caller = require_caller()
    resolved = name or app.state.default_vault
    try:
        access = access_vault(app.state, get_auth_db(app), caller, name, need)
    except VaultNotFoundError as exc:
        several = len(app.state.vaults) > 1 or vault_set_can_change()
        if name is None:
            # `vault` was left out, so the main vault was implied and this
            # account may not use it. Naming it, or telling the agent to
            # leave `vault` out, would send it round in a circle.
            if several:
                raise ToolError(
                    "You can't use the main vault; pass `vault` "
                    "(call list-vaults to see the vaults you can use)"
                ) from exc
            raise ToolError(
                "This account has no access to this server's vault; "
                "ask an admin to give it a rule"
            ) from exc
        hint = (
            "call list-vaults to see the vaults you can use"
            if several
            else "this server has one vault, so leave `vault` out"
        )
        raise ToolError(f"No vault named '{exc.name}'; {hint}") from exc
    except WriteAccessRequiredError as exc:
        raise ToolError(
            f"The vault '{resolved}' needs write access for this. Your access "
            "there is propose, which covers creating, editing and deleting a note "
            "only; nothing was written"
        ) from exc
    except VaultReadOnlyError as exc:
        if caller.read_only:
            raise ToolError(
                "This token is read-only: it can only read notes; nothing was written"
            ) from exc
        raise _read_only_refusal(app, resolved) from exc
    except VaultFolderMissingError as exc:
        raise _folder_missing(resolved) from exc
    except VaultFailedToStartError as exc:
        raise ToolError(
            f"The vault '{resolved}' failed to start (its index could not be "
            "opened or built); see the server log, nothing was written"
        ) from exc
    if indexed and not _is_indexed_soon(access.runtime):
        raise ToolError(
            f"The vault '{resolved}' is still building its index; "
            "retry in a few seconds"
        )
    return access


def _is_indexed_soon(runtime: VaultRuntime) -> bool:
    """Waits for a vault that was just created: its index takes a moment, and the
    process that builds it can hear of the vault up to a second later
    (`duties.py`). A large one takes longer than an agent should be kept."""
    until = time.monotonic() + _WAIT_FOR_INDEX_SECONDS
    # `with` would wait for its turn.
    # pylint: disable-next=consider-using-with
    if runtime.status == "indexing" and _waiting.acquire(blocking=False):
        try:
            while runtime.status == "indexing" and time.monotonic() < until:
                time.sleep(0.02)
        finally:
            _waiting.release()
    # One that is over stops being built, and its index is not whole.
    return runtime.status != "indexing" and not runtime.is_over


def _read_only_refusal(app: FastAPI, name: str) -> ToolError:
    """A write refused for want of write access to a vault `name` that is
    served. A vault served read-only says so; otherwise the caller's rule
    gives only `read`, and the message says that, because a server with one
    vault offers no `list-vaults` to learn the level from."""
    runtime: VaultRuntime | None = app.state.vaults.get(name)
    if runtime is not None and runtime.config.read_only:
        return ToolError(f"The vault '{name}' is read-only; nothing was written")
    return ToolError(
        f"The vault '{name}' is read-only for you: your access there is read, "
        "so nothing was written"
    )


def _folder_missing(name: str) -> ToolError:
    return ToolError(f"The vault '{name}' has no folder right now; nothing was written")


@contextmanager
def changing(runtime: VaultRuntime, action: str) -> Iterator[None]:
    """Around a write tool's service call: `folder_refusals_as_tool_errors`,
    and the vault's history learns whose change it is."""
    with (
        folder_refusals_as_tool_errors(runtime),
        history.change(runtime.config.root, action, require_caller().user_id, "mcp"),
    ):
        yield


@contextmanager
def folder_refusals_as_tool_errors(runtime: VaultRuntime) -> Iterator[None]:
    """Around a write tool's service call: the folder `resolve_vault` found
    can vanish before the write reaches it, and the write net
    (`read_only.py`) then refuses with `VaultFolderMissingError` -- the
    same refusal `resolve_vault` gives, as REST's app-level 503 handler
    (`main.py`) gives the same 503 as `require_writable_vault`."""
    try:
        yield
    except VaultFolderMissingError as exc:
        raise _folder_missing(runtime.config.name) from exc


@contextmanager
def refused_cursors() -> Iterator[None]:
    try:
        yield
    except InvalidCursorError as exc:
        raise ToolError(str(exc)) from exc


class RefusedCalls(Middleware):
    """Log a tool call that was refused: who asked for what, and why not. A call
    with wrong arguments is told the ones the tool takes. The first middleware,
    so that it sees what the others refuse."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await self._answer(context, call_next)
        except psycopg.OperationalError as exc:
            # In the middle of a call: before that, it is `mcp/auth.py`'s to say.
            logger.error("The database doesn't answer", exc_info=exc)
            raise ToolError(
                f"{NO_DATABASE} If this was to change something, look first whether"
                " it did"
            ) from exc

    async def _answer(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except ValidationError as exc:
            await run_in_threadpool(self._log, context.message, "wrong arguments")
            server = context.fastmcp_context
            tool = server and await server.fastmcp.get_tool(context.message.name)
            if not tool:
                raise
            taken = ", ".join(tool.parameters.get("properties", {})) or "no arguments"
            raise ToolError(f"{exc}\n{tool.name} takes: {taken}") from exc
        except ToolError as exc:
            if isinstance(exc.__cause__, psycopg.OperationalError):
                raise exc.__cause__ from None
            # What is wrong with a note can hold some of its text.
            in_note = isinstance(exc.__cause__, InvalidNoteContentError)
            reason = "the note is not valid" if in_note else str(exc)
            await run_in_threadpool(self._log, context.message, reason)
            raise
        except NotFoundError:
            await run_in_threadpool(self._log, context.message, "there is no such tool")
            raise

    def _log(self, call: mt.CallToolRequestParams, reason: str) -> None:
        """In a thread: it asks the database for the account's name."""
        caller = current_caller()
        given = call.arguments or {}
        logger.info(
            "refused %s to %s (vault %r, path %r): %s",
            _short(call.name),
            "nobody" if caller is None else _named(get_auth_db(self._app), caller),
            _short(given.get("vault")),
            _short(given.get("path")),
            _short(reason),
        )


def _named(auth_db: AccountsStore, caller: Caller) -> str:
    row = None
    # The number will do, rather than hide what was refused.
    with suppress(psycopg.OperationalError), auth_db.reading() as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE id = %s", (caller.user_id,)
        ).fetchone()
    token = "" if caller.token_id is None else f" with token {caller.token_id}"
    return f"{row['username'] if row else caller.user_id}{token}"


def _short(value: object) -> str | None:
    """One line of at most 200 characters, whatever a client sent."""
    if value is None:
        return None
    line = " ".join(str(value).split())
    # Nothing that a terminal would obey.
    line = "".join(char if char.isprintable() else "?" for char in line)
    return line if len(line) <= 200 else f"{line[:200]}…"


class AnswerLimit(Middleware):
    """Refuse an answer too long for an agent to hold (`MAX_ANSWER_CHARS`),
    naming what makes it shorter. Never cut: a part that looks whole misleads
    more than a refusal."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        result = await call_next(context)
        narrower = _HOW_TO_NARROW.get(context.message.name)
        if narrower is None:
            return result
        size = sum(
            len(block.text)
            for block in result.content
            if isinstance(block, mt.TextContent)
        )
        if size > MAX_ANSWER_CHARS:
            raise ToolError(
                f"The answer is {size} characters long, over the limit of "
                f"{MAX_ANSWER_CHARS}; call {context.message.name} again with "
                f"{narrower}"
            )
        return result


class OneVaultServer(Middleware):
    """On a server with one vault, which offers no list-vaults, say in the
    listed tools what list-vaults would: the note-writing tools name the vault's
    link format as it is now. Every tool's `vault` argument is left out, as each
    costs a session tokens; a client that sends it all the same is answered.
    Rewrites the listed tools only; calls never read them."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        state = self._app.state
        guidance = _LINK_GUIDANCE[state.vaults[state.default_vault].config.link_format]
        return [
            _without_vault_argument(_name_link_format(tool, guidance))
            for tool in await call_next(context)
        ]


class ProposalTools(Middleware):
    """List the tools for proposals only to a caller with propose access
    somewhere: every tool listed costs each session context."""

    def __init__(self, app: FastAPI, names: Sequence[str]) -> None:
        self._app = app
        self._names = names

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        caller = current_caller()
        if caller is not None and await run_in_threadpool(self._proposes, caller):
            return tools
        return [tool for tool in tools if tool.name not in self._names]

    def _proposes(self, caller: Caller) -> bool:
        return any(
            not runtime.removed
            and caller_role(get_auth_db(self._app), caller, runtime) == "propose"
            for runtime in self._app.state.vaults.values()
        )


def link_guidance_in(tool: Tool) -> str:
    """What a listed tool that writes notes says about links."""
    said = tool.description or ""
    known = (_MIXED_LINK_GUIDANCE, *_LINK_GUIDANCE.values())
    return next((guidance for guidance in known if guidance in said), "")


def _name_link_format(tool: Tool, guidance: str) -> Tool:
    if _LIVE_LINK_GUIDANCE not in (tool.description or ""):
        return tool
    description = (tool.description or "").replace(_LIVE_LINK_GUIDANCE, guidance)
    return tool.model_copy(update={"description": description})


def _without_vault_argument(tool: Tool) -> Tool:
    if "vault" not in tool.parameters.get("properties", {}):
        return tool
    parameters = copy.deepcopy(tool.parameters)
    del parameters["properties"]["vault"]
    return tool.model_copy(update={"parameters": parameters})


def offers_writes(configs: list[VaultConfig]) -> bool:
    """Whether the write tools are offered: when at least one vault can be
    written, or vaults can be created later (`vault_set_can_change`), which
    may be writable. A single read-only vault gets only the read tools, so
    `tools/list` never offers an agent a write it would always be refused;
    otherwise `resolve_vault` refuses a read-only target per call."""
    return vault_set_can_change() or any(not config.read_only for config in configs)


def link_guidance(configs: list[VaultConfig]) -> str:
    """How the note-writing tools tell an assistant to write links. Never the
    vaults' format itself, which can change in the app after the tools are
    registered (KTD11): a pointer to list-vaults, which gives each vault's
    live `link_format`. Where list-vaults is not offered (one vault, no way to
    add more), a mark that `OneVaultServer` replaces with the live format."""
    if len(configs) < 2 and not vault_set_can_change():
        return _LIVE_LINK_GUIDANCE
    return _MIXED_LINK_GUIDANCE
