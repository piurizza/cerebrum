from __future__ import annotations

import logging
import posixpath
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated, Any, cast

import pydantic_core
from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import Field

from cerebrum.accounts.vault_access import at_least
from cerebrum.auth import Caller
from cerebrum.index.db import marked_bodies
from cerebrum.index.indexer import move_in_index
from cerebrum.index.indexer import remove_note as remove_note_from_index
from cerebrum.index.indexer import upsert_note as upsert_note_in_index
from cerebrum.index.paging import list_notes_page
from cerebrum.index.relinking import notes_to_relink
from cerebrum.index.scope import NoteScope
from cerebrum.mcp.context import (
    INDEX_LAG_WARNING,
    NEEDS_WRITE,
    CursorArg,
    NoteList,
    PageLimit,
    VaultArg,
    changing,
    get_auth_db,
    link_guidance,
    note_list,
    offers_writes,
    record_mcp_activity,
    refused_cursors,
    require_caller,
    resolve_vault,
    resolve_vault_access,
)
from cerebrum.notes.models import Note, SearchHit
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.sections import NoSuchSectionError, best_section, read_section
from cerebrum.notes.service import (
    InvalidNotePathError,
    NoteAlreadyExistsError,
    NoteNotFoundError,
    NoteVersionConflictError,
    modify_note,
    move_note,
    read_note,
    write_note,
)
from cerebrum.notes.trash import discard_note, in_trash, restore_note, restores_to
from cerebrum.proposals import Proposal, ProposalError, VaultProposals, follow_move
from cerebrum.read_log import record_read
from cerebrum.search import hybrid
from cerebrum.search.similar import similar_note
from cerebrum.settings import VaultConfig, get_settings
from cerebrum.vaults import VaultRuntime

logger = logging.getLogger(__name__)

# The longest note get-note gives whole: under `MAX_ANSWER_CHARS`, with room
# for the blocks after the text.
MAX_NOTE_CHARS = 190_000
# A search names the section to read in a note longer than this, about 1,000
# tokens. A shorter one costs little to read whole.
LONG_NOTE_CHARS = 4_000
# How many of the best hits come with all there is to say about them. The rest
# are there in case none of these is the note, for which their names do.
_FULL_HITS = 5
# The most characters of section names in a refusal or a cut note's answer.
_SECTION_NAMES_CHARS = 2_000
# Most hits an agent gets back: each one costs it context to read.
SEARCH_LIMIT = 10
_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}
_CREATE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
}
_UPDATE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": True,
}
_EDIT_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
}
_APPEND_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
}
_DELETE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
}
_WHOLE_DOCUMENT_WARNING = (
    "Replaces the whole note, frontmatter included: not a patch. Refused if "
    "the note changed since base_version."
)

# The explicit way to skip the version check: replace or delete whatever is
# there. Named only in the argument's description, never in a refusal, or a
# refused caller would take it instead of reading the note again.
_ANY_VERSION = "*"
_BaseVersion = Annotated[
    str,
    Field(
        description=(
            "The version get-note, create-note or update-note gave for this "
            "note; '*' only if told to overwrite whatever is there"
        )
    ),
]
_SectionArg = Annotated[
    str | None,
    Field(description="A heading, such as a hit's `section`; 'Above > Heading' too"),
]
_DeleteBaseVersion = Annotated[
    str | None,
    Field(description="Refuse if the note changed since this version"),
]


# A description longer than this is cut in a search hit: it is only there to
# help an agent pick a note, and `get-note` has the rest.
_DESCRIPTION_LIMIT = 300


def _shorten(text: str) -> str:
    if len(text) <= _DESCRIPTION_LIMIT:
        return text
    return text[: _DESCRIPTION_LIMIT - 1].rstrip() + "…"


def _words(text: str) -> list[str]:
    return re.split(r"[\s_-]+", unicodedata.normalize("NFC", text).casefold())


def _named_hit(hit: SearchHit) -> dict[str, Any]:
    """The path, and the title where the file's name doesn't say it already."""
    named: dict[str, Any] = {"path": hit.path}
    if _words(hit.title) != _words(PurePosixPath(hit.path).stem):
        named["title"] = hit.title
    if hit.superseded_by:
        named["superseded_by"] = hit.superseded_by
    return named


def _lean_hit(hit: SearchHit, section: str | None = None) -> dict[str, Any]:
    """A search hit for an agent: what it needs to pick a note, and nothing
    empty. `created` is left out; every field costs the agent tokens."""
    lean = _named_hit(hit)
    if hit.score is not None:
        lean["score"] = float(f"{hit.score:.2g}")
        lean["match"] = hit.match
    if hit.tags:
        lean["tags"] = hit.tags
    if hit.updated:
        lean["updated"] = hit.updated.date().isoformat()
    if hit.description:
        lean["description"] = _shorten(hit.description)
    if section:
        lean["section"] = section
    return lean


def _hits_answer(hits: list[dict[str, Any]], said: list[str]) -> ToolResult:
    """What the library makes of the list, but made once: it converts a list
    three times over, which took longer than the search."""
    texts = [pydantic_core.to_json(hits).decode()]
    if said:
        texts.append(" ".join(said))
    return ToolResult(
        content=[TextContent(type="text", text=text) for text in texts],
        structured_content={"result": hits},
        meta={"fastmcp": {"wrap_result": True}},
    )


def _sections_to_read(
    conn: sqlite3.Connection, query: str, hits: list[SearchHit]
) -> dict[str, str | None]:
    """The section where the words of `query` are, by path, for the long notes
    among the first `hits`."""
    best = [hit.path for hit in hits[:_FULL_HITS]]
    return {
        path: best_section(body)
        for path, body in marked_bodies(conn, query, best).items()
        if len(body) > LONG_NOTE_CHARS
    }


def _listed(names: list[str]) -> str:
    listed = ""
    for number, name in enumerate(names):
        if len(listed) + len(name) > _SECTION_NAMES_CHARS:
            return f"{listed}; and {len(names) - number} more"
        listed += f"; {name!r}" if listed else repr(name)
    return listed


def _repair_notice(note: Note) -> list[TextContent]:
    """A block of its own, so an agent that sends the text back repaired doesn't
    save it."""
    if note.problem is None:
        return []
    return [
        TextContent(
            type="text",
            text="This note needs repair; until then it has no title or "
            "tags, and append-to-note and set-task-done are refused. "
            f"{note.problem}",
        )
    ]


def _section_answer(note: Note, name: str, max_chars: int) -> ToolResult:
    """The part of a note under one heading, and which part it is. Without a
    version: with one, update-note would replace the whole note with it."""
    try:
        text, inner = read_section(note.content, name)
    except NoSuchSectionError as exc:
        what = "Several sections" if exc.matched else "No section"
        raise ToolError(
            f"{what} of '{note.path}' named {name!r}. "
            + (f"It has: {_listed(exc.names)}" if exc.names else "It has no headings")
        ) from exc
    about = f"This section only, of a note of {len(note.content)} characters."
    if inner:
        about += f" Read its own sections one by one: {_listed(inner)}"
    if len(text) > max_chars:
        about = f"Cut: the first {max_chars} of {len(text)} characters. {about}"
    return ToolResult(
        content=[
            TextContent(type="text", text=text[:max_chars]),
            TextContent(type="text", text=about),
            *_repair_notice(note),
        ]
    )


def _invalid_path_error(path: str, exc: InvalidNotePathError) -> ToolError:
    return ToolError(exc.reason or f"'{path}' is not a valid note path")


def _stale_version_error(path: str) -> ToolError:
    # Carries no version: a caller could retry with it without reading, and
    # lose the other change anyway.
    return ToolError(
        f"'{path}' changed since that version, so nothing was written; call "
        "get-note again, reapply your change to what it returns, and retry"
    )


def _expected_version(base_version: str | None) -> str | None:
    """The version the service must find on disk; None checks nothing."""
    return None if base_version == _ANY_VERSION else base_version


def _saved(note: Note) -> str:
    """The answer of a tool that wrote the whole note: one line, with the
    version the next `base_version` can use without reading the note again."""
    return f"Saved '{note.path}' (version {note.version})"


def _warning_of_similar(runtime: VaultRuntime, note: Note) -> str:
    try:
        similar = similar_note(runtime.conn, note.path, runtime.config.templates_folder)
    except sqlite3.Error:  # The note is saved; only the advice is missing.
        logger.exception("Failed to look for notes similar to %s", note.path)
        similar = None
    if similar is None:
        return ""
    # `!r`: a file made outside the app can have any name, line breaks included.
    return (
        f"\n{similar!r} says nearly the same. If the new note replaces it, set "
        f"superseded_by: {note.path} in its frontmatter; if one of the two is not "
        "needed, keep the other."
    )


def _saved_in_part(note: Note) -> str:
    """The answer of a tool that changed part of a note. No version: the rest
    may hold someone else's change the caller never read, and with a version
    that covers it `update-note` would erase it."""
    return f"Saved '{note.path}'"


def register_notes_tools(
    mcp: FastMCP, app: FastAPI, configs: list[VaultConfig]
) -> None:
    """Register the note tools against `mcp`, closing over `app` (KTD8) to
    reach each call's vault (`resolve_vault`) the way REST routes reach
    theirs. The write tools are offered only when some vault in `configs`
    can be written (`offers_writes`)."""
    _register_notes_read_tools(mcp, app, get_settings().mcp_search_by_meaning)
    if offers_writes(configs):
        _register_notes_write_tools(mcp, app, link_guidance(configs))
        _register_delete_tool(mcp, app)
        _register_move_tool(mcp, app)


def _search_description(by_meaning: bool) -> str:
    """search-notes' description: with `by_meaning`, the tool also matches
    notes worded otherwise and always returns the closest ones."""
    matches = (
        "A note matches if it has any of the query's words (or words starting "
        "with them) or says the same in other words or another language; all "
        "the words and close meaning rank first"
        if by_meaning
        else "A note matches if it has any of the query's words (or words "
        "starting with them); notes with all of them rank first"
    )
    no_match = (
        "The closest notes come back even when none is about the query, so "
        "check titles before relying on a hit."
        if by_meaning
        else "No match returns an empty list."
    )
    return (
        "Call this to find notes about a topic, then read one with get-note. "
        f"{matches}, title and description above body. Quoted "
        "words must stand together. Returns at most 10 "
        "hits (path, title if the file name differs, tags, updated, "
        "description), best first, no content; after the fifth only path and "
        "title. A long note has the `section` with the words: pass it to "
        "get-note. `match`: whether a note has all or some "
        "of the words, or is close in meaning; compare a `score` only within "
        "one `match`. "
        "'#tag' keeps notes with that tag or one nested under it "
        "('#work' matches 'work/clientA'), '-#tag' drops them, "
        "'#\"two words\"' quotes a tag with a space; several tags must all "
        "match, case ignored, '#42' stays a word. 'status:open', "
        "'due<2027-01-15' and '-owner:*' filter by a frontmatter key, on its "
        "whole value ('state:\"on hold\"'). Only filters lists the first "
        f"10 notes, by path; use list-notes for all. {no_match} "
        f"{INDEX_LAG_WARNING}"
    )


def _register_notes_read_tools(mcp: FastMCP, app: FastAPI, by_meaning: bool) -> None:
    @mcp.tool(
        name="list-notes",
        description=(
            "Call this to list notes by path: path, title, tags, timestamps, "
            "no content (use get-note), and the total. To find a topic, use "
            "search-notes. Narrow with `folder` (subfolders included) and "
            "`changed_since`, a UTC time: files dated then or later, not "
            f"deletions. {INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    # The arguments are the filters and the page, each optional.
    def list_notes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        folder: str = "",
        changed_since: datetime | None = None,
        limit: PageLimit = 100,
        cursor: CursorArg = None,
        vault: VaultArg = None,
    ) -> NoteList:
        conn = resolve_vault(app, vault, "read", indexed=True).conn
        with refused_cursors():
            return note_list(
                list_notes_page(
                    conn,
                    limit=limit,
                    cursor=cursor,
                    scope=NoteScope(folder, changed_since),
                )
            )

    @mcp.tool(
        name="get-note",
        output_schema=None,
        description=(
            "Call this to read a note by vault-relative path (e.g. "
            "'projects/cerebrum.md'). Returns the markdown as stored, "
            "frontmatter included, then its version (for base_version) in a "
            "separate block that is not part of the note. With `section`, only "
            "the part under that heading, enough for edit-note. A section, or a "
            "note cut at `max_chars`, has no version."
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def get_note(
        path: str,
        section: _SectionArg = None,
        max_chars: Annotated[int, Field(ge=1, le=MAX_NOTE_CHARS)] = 100_000,
        vault: VaultArg = None,
    ) -> ToolResult:
        access = resolve_vault_access(app, vault, "read")
        root = access.runtime.config.root
        # Whoever may only read should not go on reading what was deleted.
        if in_trash(root, path) and not at_least(access.role, "write"):
            raise ToolError("Reading deleted notes needs write access to the vault")
        try:
            note = read_note(root, path)
        except NoteNotFoundError as exc:
            raise ToolError(f"No note exists at '{path}'") from exc
        except InvalidNotePathError as exc:
            raise _invalid_path_error(path, exc) from exc
        except InvalidNoteContentError as exc:
            raise ToolError(str(exc)) from exc
        record_read(
            get_auth_db(app), require_caller(), "mcp", access.runtime, note.path
        )
        if section:
            return _section_answer(note, section, max_chars)
        # A cut note gets no version: with one, update-note would replace the
        # whole note with the part the caller read.
        cut = len(note.content) > max_chars
        about = (
            f"Cut: the first {max_chars} of {len(note.content)} characters. "
            + (
                f"Raise max_chars (at most {MAX_NOTE_CHARS}) or name a `section` "
                "to read more. "
                if max_chars < MAX_NOTE_CHARS
                else "The rest can't be read here. "
            )
            + "edit-note works without reading it all"
            if cut
            else f"version: {note.version}"
        )
        content = [
            TextContent(type="text", text=note.content[:max_chars]),
            TextContent(type="text", text=about),
        ]
        return ToolResult(content=[*content, *_repair_notice(note)])

    @mcp.tool(
        name="search-notes",
        description=_search_description(by_meaning),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    def search_notes(
        query: str = "",
        mode: hybrid.Mode | None = None,
        folder: str = "",
        vault: VaultArg = None,
    ) -> list[dict[str, Any]]:
        conn = resolve_vault(app, vault, "read", indexed=True).conn
        answer = hybrid.answer(
            conn,
            query,
            SEARCH_LIMIT,
            mode=mode or (None if by_meaning else "keyword"),
            scope=NoteScope(folder),
        )
        sections = _sections_to_read(conn, answer.corrected or query, answer.hits)
        # A listing by filters has no best hits.
        full = _FULL_HITS if answer.mode else SEARCH_LIMIT
        hits = [
            _lean_hit(hit, sections.get(hit.path)) if rank < full else _named_hit(hit)
            for rank, hit in enumerate(answer.hits)
        ]
        # Said beside the hits, which stay a list.
        said = []
        if answer.skipped is not None:
            said.append(
                f"Search by meaning was skipped: {answer.skipped}. These notes "
                "match by words only."
            )
        if answer.corrected is not None:
            said.append(
                "No note matches your query. These notes match "
                f"{answer.corrected!r}, the nearest words the vault has."
            )
        return cast(list[dict[str, Any]], _hits_answer(hits, said))


class _Proposing:
    """What a create, edit or delete tool does for a caller with propose
    access: nothing to the vault (`proposals.py`)."""

    def __init__(self, app: FastAPI, runtime: VaultRuntime) -> None:
        self._app = app
        self._runtime = runtime
        self._store = VaultProposals(get_auth_db(app), runtime.config)

    def _told(
        self, path: str, propose: Callable[[Caller], Proposal], *, replaces: bool = True
    ) -> str:
        caller = require_caller()
        try:
            made = propose(caller)
        except NoteAlreadyExistsError as exc:
            raise ToolError(f"A note already exists at '{path}'") from exc
        except NoteNotFoundError as exc:
            raise ToolError(f"No note exists at '{path}'") from exc
        except NoteVersionConflictError as exc:
            raise _stale_version_error(path) from exc
        except InvalidNotePathError as exc:
            raise _invalid_path_error(path, exc) from exc
        except (InvalidNoteContentError, ProposalError) as exc:
            raise ToolError(str(exc)) from exc
        detail: dict[str, object] = {"proposal": made.id, "kind": made.kind}
        record_mcp_activity(self._app, self._runtime, "propose", made.path, detail)
        replaced = ""
        if replaces and made.revision > 1:
            replaced = ", in place of what you proposed for it before"
        return (
            f"Proposed as {made.id}{replaced}: '{made.path}' stays as it is until "
            "someone with write access accepts it (see list-proposals)"
        )

    def save(  # pylint: disable=too-many-arguments
        self,
        path: str,
        content: str,
        *,
        must_not_exist: bool = False,
        must_exist: bool = False,
        expected_version: str | None = None,
    ) -> str:
        path = posixpath.normpath(path)
        return self._told(
            path,
            lambda caller: self._store.save(
                caller,
                "mcp",
                path,
                content,
                must_not_exist=must_not_exist,
                must_exist=must_exist,
                expected_version=expected_version,
            ),
        )

    def modify(self, path: str, change: Callable[[str], str]) -> str:
        path = posixpath.normpath(path)
        return self._told(
            path,
            lambda caller: self._store.modify(caller, "mcp", path, change),
            replaces=False,
        )

    def delete(self, path: str, expected_version: str | None) -> str:
        return self._told(
            path,
            lambda caller: self._store.delete(
                caller, "mcp", path, expected_version=expected_version
            ),
        )


def _resolve_for_change(
    app: FastAPI, vault: str | None
) -> tuple[VaultRuntime, _Proposing | None]:
    """The vault a create, edit or delete tool addresses. A caller with
    write access or more goes on to change the note; one that may only
    propose gets the second value to do it with instead."""
    access = resolve_vault_access(app, vault, "propose")
    if at_least(access.role, "write"):
        return access.runtime, None
    return access.runtime, _Proposing(app, access.runtime)


# Said in every tool that changes a note.
_PROPOSED_INSTEAD = "With propose access it proposes the change."


def _register_notes_write_tools(mcp: FastMCP, app: FastAPI, link_guidance: str) -> None:
    @mcp.tool(
        name="create-note",
        output_schema=None,
        description=(
            "Call this to create a new note at a vault-relative path (e.g. "
            "'projects/cerebrum.md'). Fails if one exists there: use "
            f"update-note. Returns a short confirmation. {_PROPOSED_INSTEAD} "
            f"{link_guidance}"
        ),
        annotations=_CREATE_ANNOTATIONS,
    )
    def create_note(path: str, content: str, vault: VaultArg = None) -> str:
        runtime, proposing = _resolve_for_change(app, vault)
        if proposing is not None:
            return proposing.save(path, content, must_not_exist=True)
        try:
            note = _write_and_sync_index(runtime, path, content, must_not_exist=True)
        except NoteAlreadyExistsError as exc:
            raise ToolError(f"A note already exists at '{path}'") from exc
        record_mcp_activity(app, runtime, "create", path)
        return _saved(note) + _warning_of_similar(runtime, note)

    @mcp.tool(
        name="update-note",
        output_schema=None,
        description=(
            "Call this to replace an existing note's content. Fails if none "
            f"exists there: use create-note. {_WHOLE_DOCUMENT_WARNING} "
            f"{_PROPOSED_INSTEAD} {link_guidance}"
        ),
        annotations=_UPDATE_ANNOTATIONS,
    )
    def update_note(
        path: str, content: str, base_version: _BaseVersion, vault: VaultArg = None
    ) -> str:
        runtime, proposing = _resolve_for_change(app, vault)
        if proposing is not None:
            return proposing.save(
                path,
                content,
                must_exist=True,
                expected_version=_expected_version(base_version),
            )
        try:
            note = _write_and_sync_index(
                runtime,
                path,
                content,
                must_exist=True,
                expected_version=_expected_version(base_version),
            )
        except NoteNotFoundError as exc:
            raise ToolError(f"No note exists at '{path}'") from exc
        record_mcp_activity(app, runtime, "edit", path)
        return _saved(note)

    @mcp.tool(
        name="append-to-note",
        output_schema=None,
        description=(
            "Call this to add markdown at the end of an existing note (a "
            "section, a log entry), after a blank line. The rest is kept and "
            "no concurrent edit is lost. Fails if the note is missing. "
            f"{_PROPOSED_INSTEAD} {link_guidance}"
        ),
        annotations=_APPEND_ANNOTATIONS,
    )
    def append_to_note(path: str, content: str, vault: VaultArg = None) -> str:
        runtime, proposing = _resolve_for_change(app, vault)
        addition = content.strip("\n")
        if not addition.strip():
            raise ToolError("Nothing to append: content is empty")

        def append(raw: str) -> str:
            return f"{raw.rstrip()}\n\n{addition}\n"

        if proposing is not None:
            return proposing.modify(path, append)
        note = _modify_and_sync_index(runtime, path, append)
        record_mcp_activity(app, runtime, "edit", path)
        return _saved_in_part(note)

    @mcp.tool(
        name="edit-note",
        output_schema=None,
        description=(
            "Call this to replace `old_text` with `new_text` in an existing "
            "note. `old_text` must appear exactly once as get-note returns "
            "it (frontmatter included): copy it verbatim with enough context "
            "to be unique. To insert, repeat a nearby line in `new_text`. "
            "Changes nothing if it is empty, missing or ambiguous. "
            f"{_PROPOSED_INSTEAD} {link_guidance}"
        ),
        annotations=_EDIT_ANNOTATIONS,
    )
    def edit_note(
        path: str, old_text: str, new_text: str, vault: VaultArg = None
    ) -> str:
        runtime, proposing = _resolve_for_change(app, vault)
        if not old_text:
            raise ToolError("old_text is empty: pass the exact text to replace")

        def edit(raw: str) -> str:
            matches = raw.count(old_text)
            if matches == 0:
                raise ToolError(
                    f"old_text was not found in '{path}'; read it with get-note "
                    "and copy the text exactly"
                )
            if matches > 1:
                raise ToolError(
                    f"old_text appears {matches} times in '{path}'; include more "
                    "surrounding text so it matches exactly once"
                )
            return raw.replace(old_text, new_text, 1)

        if proposing is not None:
            return proposing.modify(path, edit)
        note = _modify_and_sync_index(runtime, path, edit)
        record_mcp_activity(app, runtime, "edit", path)
        return _saved_in_part(note)


def _register_delete_tool(mcp: FastMCP, app: FastAPI) -> None:
    days = get_settings().cerebrum_trash_retention_days
    fate = (
        f"It can be restored for {days} days: move-note it from the path in "
        "the answer to its old one. "
        if days
        else "This is final. "
    )

    @mcp.tool(
        name="delete-note",
        output_schema=None,
        description=(
            f"Call this to delete a note and its attachments. {fate}"
            "Links to it from other notes stay and show as unresolved. "
            f"{_PROPOSED_INSTEAD}"
        ),
        annotations=_DELETE_ANNOTATIONS,
    )
    def delete_note_tool(
        path: str,
        base_version: _DeleteBaseVersion = None,
        vault: VaultArg = None,
    ) -> str:
        runtime, proposing = _resolve_for_change(app, vault)
        # Links and the index know a note by one spelling of its path.
        path = posixpath.normpath(path)
        if proposing is not None:
            return proposing.delete(path, _expected_version(base_version))
        try:
            with changing(runtime, "delete"):
                trashed = discard_note(
                    runtime.config.root,
                    path,
                    retention_days=get_settings().cerebrum_trash_retention_days,
                    expected_version=_expected_version(base_version),
                )
        except NoteVersionConflictError as exc:
            raise _stale_version_error(path) from exc
        except NoteNotFoundError as exc:
            raise ToolError(f"No note exists at '{path}'") from exc
        except InvalidNotePathError as exc:
            raise _invalid_path_error(path, exc) from exc
        # Same reasoning as the upsert in _sync_index: the file is gone, so a
        # failed index update must not report the delete as failed.
        try:
            remove_note_from_index(runtime.conn, path)
        except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
            logger.exception(
                "Failed to update index for %s after a successful delete", path
            )
        detail: dict[str, object] | None = {"trash": trashed} if trashed else None
        record_mcp_activity(app, runtime, "delete", path, detail)
        if trashed is None:
            return f"Deleted '{path}'"
        return f"Deleted '{path}'. It is in the trash at '{trashed}'"


def _register_move_tool(mcp: FastMCP, app: FastAPI) -> None:
    @mcp.tool(
        name="move-note",
        output_schema=None,
        description=(
            "Call this to rename a note or move it to another folder, with "
            "its attachments. Links to it in other notes, and its own, are "
            "rewritten to keep working. Fails if a note exists at `new_path`. "
            "The title in its frontmatter stays: change it with edit-note. "
            f"{NEEDS_WRITE}"
        ),
        annotations=_EDIT_ANNOTATIONS,
    )
    def move_note_tool(path: str, new_path: str, vault: VaultArg = None) -> str:
        # `write`, as for the REST move: a proposal covers creating, editing
        # and deleting a note only.
        runtime = resolve_vault(app, vault, "write")
        # Links and the index know a note by one spelling of its path.
        path, new_path = posixpath.normpath(path), posixpath.normpath(new_path)
        if path == new_path:
            raise ToolError("new_path is the path the note already has")
        try:
            is_restore = restores_to(path, new_path)
            with changing(runtime, "restore" if is_restore else "move"):
                if is_restore:
                    restore_note(runtime.config.root, path)
                    _sync_index(runtime, new_path)
                    record_mcp_activity(app, runtime, "restore", new_path)
                    return f"Restored '{new_path}'"
                _, relinked = move_note(
                    runtime.config.root,
                    path,
                    new_path,
                    notes_to_read=notes_to_relink(runtime.conn),
                )
        except NoteNotFoundError as exc:
            raise ToolError(f"No note exists at '{path}'") from exc
        except NoteAlreadyExistsError as exc:
            raise ToolError(f"A note already exists at '{new_path}'") from exc
        except InvalidNotePathError as exc:
            raise _invalid_path_error(str(exc), exc) from exc
        except InvalidNoteContentError as exc:
            raise ToolError(f"Nothing was moved. {exc}") from exc
        move_in_index(runtime.conn, runtime.config.root, (path, new_path), relinked)
        follow_move(get_auth_db(app), runtime.config, path, new_path)
        record_mcp_activity(app, runtime, "move", new_path, {"from": path})
        return f"Moved to '{new_path}'; notes relinked: {len(relinked)}"


def _write_and_sync_index(  # pylint: disable=too-many-arguments
    runtime: VaultRuntime,
    path: str,
    content: str,
    *,
    must_not_exist: bool = False,
    must_exist: bool = False,
    expected_version: str | None = None,
) -> Note:
    # create-note/update-note widen write_note()'s caller population from
    # the trusted local frontend to remote third-party LLM clients. Verified
    # safe: python-frontmatter's default YAML handler parses frontmatter
    # with yaml.SafeLoader (see frontmatter/default_handlers.py), not an
    # executing/unsafe loader -- a one-time check, not a per-call assertion.
    #
    # must_not_exist/must_exist are threaded straight through to write_note,
    # whose own file_lock critical section evaluates them atomically with
    # the write itself -- closing the race an earlier, separate unlocked
    # read_note() pre-check here could not (R5). NoteAlreadyExistsError/
    # NoteNotFoundError raised by that check are intentionally NOT caught
    # here; they propagate to create_note/update_note, which translate them
    # to the same ToolError messages the old pre-check produced.
    try:
        with changing(runtime, "edit"):
            note = write_note(
                runtime.config.root,
                path,
                content,
                must_not_exist=must_not_exist,
                must_exist=must_exist,
                expected_version=expected_version,
            )
    except NoteVersionConflictError as exc:
        raise _stale_version_error(path) from exc
    except InvalidNotePathError as exc:
        raise _invalid_path_error(path, exc) from exc
    except InvalidNoteContentError as exc:
        raise ToolError(str(exc)) from exc
    _sync_index(runtime, path)
    return note


def _modify_and_sync_index(
    runtime: VaultRuntime, path: str, change: Callable[[str], str]
) -> Note:
    try:
        with changing(runtime, "edit"):
            note = modify_note(runtime.config.root, path, change)
    except NoteNotFoundError as exc:
        raise ToolError(f"No note exists at '{path}'") from exc
    except InvalidNotePathError as exc:
        raise _invalid_path_error(path, exc) from exc
    except InvalidNoteContentError as exc:
        raise ToolError(str(exc)) from exc
    _sync_index(runtime, path)
    return note


def _sync_index(runtime: VaultRuntime, path: str) -> None:
    # The file (source of truth) is already saved. An index-write failure
    # here must not turn a successful save into a misleading tool error --
    # the index is a disposable cache and self-heals on the next startup
    # rescan (see SPEC.md), mirroring `api/notes.py`'s `put_note` idiom.
    try:
        upsert_note_in_index(runtime.conn, runtime.config.root, path)
    except Exception:  # noqa: BLE001 -- index is a rebuildable cache (see SPEC.md)
        logger.exception("Failed to update index for %s after a successful write", path)
