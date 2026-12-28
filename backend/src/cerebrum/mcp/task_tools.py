from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import FastAPI
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from cerebrum.index.indexer import sync_note_in_index
from cerebrum.index.search_query import ParsedQuery, normalize_tag
from cerebrum.mcp.context import (
    INDEX_LAG_WARNING,
    NEEDS_WRITE,
    PageLimit,
    VaultArg,
    changing,
    offers_writes,
    record_mcp_activity,
    resolve_vault,
)
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import InvalidNotePathError, NoteNotFoundError
from cerebrum.settings import VaultConfig
from cerebrum.settings_store import current_settings
from cerebrum.tasks.models import TaskItem, parse_iso_day
from cerebrum.tasks.service import (
    EmptyTaskTextError,
    TaskConflictError,
    add_task,
    daily_note_path,
    default_daily_heading,
    list_done_tasks,
    list_open_tasks,
    set_task_done,
)
from cerebrum.vaults import VaultRuntime

_READ_ONLY_ANNOTATIONS = {"readOnlyHint": True, "idempotentHint": True}
_ADD_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
}
_SET_DONE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
}
_DATE_GUIDANCE = (
    "`date` is the user's today (YYYY-MM-DD); omit it to use today in the "
    "vault's time zone (date_used says which)."
)


# list-tasks says what a task has; every tool that says it again costs each
# session's context.
_TASK_WRITTEN = {"type": "object"}


class TaskList(BaseModel):
    tasks: list[TaskItem]
    # How many tasks matched before `limit` cut the list short.
    total: int
    # Done lists only: the today the window ends on, and its first day.
    date_used: date | None
    since: date | None


class TaskWrite(BaseModel):
    task: TaskItem
    # The day the task was added under, or the tick recorded; None for an
    # untick.
    date_used: date | None


class TaskTick(TaskWrite):
    changed: bool


def _now() -> datetime:
    # Its own function so tests can stand in a fixed moment.
    return datetime.now(UTC)


def _day(raw: str | None) -> date:
    """The day an assistant gave, or today in the vault's time zone."""
    if raw is None:
        return current_settings().vault_date(_now())
    try:
        return parse_iso_day(raw)
    except ValueError as exc:
        raise ToolError(f"date {raw!r} must be a date written as YYYY-MM-DD") from exc


def register_task_tools(mcp: FastMCP, app: FastAPI, configs: list[VaultConfig]) -> None:
    """Register the task tools against `mcp`, closing over `app` the way
    `register_notes_tools` does. Without a writable vault in `configs`,
    only list-tasks."""
    _register_task_read_tools(mcp, app)
    if offers_writes(configs):
        _register_task_write_tools(mcp, app)


def _register_task_read_tools(mcp: FastMCP, app: FastAPI) -> None:
    @mcp.tool(
        name="list-tasks",
        description=(
            "Call this to list tasks (`- [ ]` checkboxes), before set-task-done. "
            "`status` 'open' lists unticked ones; 'done' those ticked in the "
            "last `days` days, newest first. Narrow with `tags` (the note's; "
            "'garden' matches 'garden/herbs', '-wip' drops, all must match), "
            "`folder` (subfolders included) and `text` (every word in the "
            "task). Gives path, line, text, done, done_date, the note's title "
            f"and tags, and the total before `limit`. {INDEX_LAG_WARNING}"
        ),
        annotations=_READ_ONLY_ANNOTATIONS,
    )
    # The arguments are the filters the tool offers, each optional.
    def list_tasks(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        status: Literal["open", "done"] = "open",
        # Ten years at most, which also keeps the window's first day a date.
        days: Annotated[int, Field(ge=1, le=3650)] = 14,
        tags: list[str] | None = None,
        folder: str = "",
        text: str = "",
        limit: PageLimit = 100,
        vault: VaultArg = None,
    ) -> TaskList:
        runtime = resolve_vault(app, vault, "read", indexed=True)
        templates_folder = runtime.config.templates_folder
        today: date | None = None
        since: date | None = None
        if status == "done":
            today = _day(None)
            since = today - timedelta(days=days - 1)
            tasks = list_done_tasks(runtime.index, since, templates_folder)
        else:
            tasks = list_open_tasks(runtime.index, templates_folder)
        matching = _filter(tasks, tags or [], folder, text)
        return TaskList(
            tasks=matching[:limit],
            total=len(matching),
            date_used=today,
            since=since,
        )


def _filter(
    tasks: list[TaskItem], tags: list[str], folder: str, text: str
) -> list[TaskItem]:
    """The tasks the filters keep: tags matched against the note's tags
    the way search matches them, a folder with its subfolders, and words
    that must all appear in the task's text."""
    include: list[str] = []
    exclude: list[str] = []
    for raw in tags:
        tag = raw.strip()
        excluded = tag.startswith("-")
        tag = normalize_tag(tag.removeprefix("-"))
        if tag:
            (exclude if excluded else include).append(tag)
    tag_query = ParsedQuery(text="", include=tuple(include), exclude=tuple(exclude))
    folder = folder.strip().strip("/")
    words = text.lower().split()
    return [
        task
        for task in tasks
        if tag_query.matches(task.tags)
        and (not folder or task.path.startswith(f"{folder}/"))
        and all(word in task.text.lower() for word in words)
    ]


def _register_task_write_tools(mcp: FastMCP, app: FastAPI) -> None:
    @mcp.tool(
        name="add-task",
        description=(
            "Call this to add a task to a day's daily note (created if "
            "missing). `text` is one line, without `- [ ]`. "
            f"{_DATE_GUIDANCE} Returns the task with its path and line. "
            f"{NEEDS_WRITE}"
        ),
        annotations=_ADD_ANNOTATIONS,
        output_schema=_TASK_WRITTEN,
    )
    def add_task_tool(
        text: str, date: str | None = None, vault: VaultArg = None
    ) -> TaskWrite:
        runtime = resolve_vault(app, vault, "write")
        config = runtime.config
        day = _day(date)
        path = daily_note_path(config.daily_note_folder, day)
        with changing(runtime, "task-add"), _refusals_as_tool_errors(path):
            note, task = add_task(
                config.root,
                config.daily_note_folder,
                day,
                text,
                heading=default_daily_heading(day, config.daily_heading),
            )
        _sync_index(runtime, note.path)
        record_mcp_activity(app, runtime, "task-add", note.path)
        return TaskWrite(task=task, date_used=day)

    @mcp.tool(
        name="set-task-done",
        description=(
            "Call this to tick (`done` true) or untick a task. Pass `path`, "
            "`line` and `text` exactly as list-tasks gave them; nothing else "
            f"changes. A tick adds a done date. `changed` is false if it was "
            f"so already. {_DATE_GUIDANCE} Fails if the "
            "note changed since listing: call list-tasks again. "
            f"{NEEDS_WRITE}"
        ),
        annotations=_SET_DONE_ANNOTATIONS,
        output_schema=_TASK_WRITTEN,
    )
    # The arguments are the task's locator, the change and the vault.
    def set_task_done_tool(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        path: str,
        line: int,
        text: str,
        done: bool,
        date: str | None = None,
        vault: VaultArg = None,
    ) -> TaskTick:
        runtime = resolve_vault(app, vault, "write")
        day = _day(date) if done else None
        action = "task-done" if done else "task-undone"
        with changing(runtime, action), _refusals_as_tool_errors(path):
            try:
                _, task, changed = set_task_done(
                    runtime.config.root,
                    path,
                    line,
                    text,
                    done=done,
                    day=day,
                )
            # The index listed the task where it no longer is: bring the
            # note's rows up to date, so list-tasks is right next time.
            except TaskConflictError as exc:
                _sync_index(runtime, path)
                raise ToolError(
                    f"'{path}' changed since its tasks were listed, so nothing "
                    "was written; call list-tasks again and use the line and "
                    "text it returns now"
                ) from exc
            except NoteNotFoundError as exc:
                _sync_index(runtime, path)
                raise ToolError(
                    f"No note exists at '{path}' any more; call list-tasks again"
                ) from exc
        _sync_index(runtime, path)
        if changed:
            record_mcp_activity(app, runtime, action, path)
        return TaskTick(task=task, date_used=day, changed=changed)


@contextmanager
def _refusals_as_tool_errors(path: str) -> Iterator[None]:
    """A task write's refusals about `path` as ToolErrors."""
    try:
        yield
    except (TaskConflictError, EmptyTaskTextError) as exc:
        raise ToolError(str(exc)) from exc
    except InvalidNotePathError as exc:
        raise ToolError(exc.reason or f"'{path}' is not a valid note path") from exc
    except InvalidNoteContentError as exc:
        raise ToolError(str(exc)) from exc


def _sync_index(runtime: VaultRuntime, path: str) -> None:
    """Re-read `path` into the vault's index, or drop it when the file is
    gone; an index failure is logged, not reported (see
    `sync_note_in_index`)."""
    sync_note_in_index(runtime.index, runtime.config.root, path)
