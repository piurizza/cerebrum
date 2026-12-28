from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from cerebrum.activity import record_rest_activity, rest_change, rest_channel
from cerebrum.api.deps import (
    get_auth_db,
    get_caller,
    get_vault,
    refuse_unknown_query,
    require_writable_vault,
)
from cerebrum.api.paging import (
    NEXT_CURSOR_DOC,
    CursorParam,
    LimitParam,
    set_next_cursor,
)
from cerebrum.auth import Caller
from cerebrum.auth_db import AccountsStore
from cerebrum.index.indexer import sync_note_in_index
from cerebrum.notes.parser import InvalidNoteContentError
from cerebrum.notes.service import InvalidNotePathError, NoteNotFoundError
from cerebrum.read_log import record_read
from cerebrum.tasks.models import (
    AddTaskRequest,
    IsoDay,
    SetTaskDoneRequest,
    TaskItem,
    TaskWriteResponse,
)
from cerebrum.tasks.service import (
    EmptyTaskTextError,
    TaskConflictError,
    add_task,
    default_daily_heading,
    list_done_tasks,
    list_open_tasks,
    page_of_tasks,
    set_task_done,
)
from cerebrum.vaults import VaultRuntime

router = APIRouter()


@router.get(
    "/tasks",
    response_model=list[TaskItem],
    responses=NEXT_CURSOR_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
def tasks_endpoint(
    response: Response,
    limit: LimitParam = None,
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[TaskItem]:
    tasks = list_open_tasks(vault.index, vault.config.templates_folder)
    page, next_cursor = page_of_tasks(tasks, limit=limit, cursor=cursor, done=False)
    set_next_cursor(response, next_cursor)
    return page


@router.get(
    "/tasks/done",
    response_model=list[TaskItem],
    responses=NEXT_CURSOR_DOC,
    dependencies=[Depends(refuse_unknown_query)],
)
def done_tasks_endpoint(
    response: Response,
    since: IsoDay = Query(
        description="The earliest done date to list, as YYYY-MM-DD.",
    ),
    limit: LimitParam = None,
    cursor: CursorParam = None,
    vault: VaultRuntime = Depends(get_vault),
) -> list[TaskItem]:
    tasks = list_done_tasks(vault.index, since, vault.config.templates_folder)
    page, next_cursor = page_of_tasks(tasks, limit=limit, cursor=cursor, done=True)
    set_next_cursor(response, next_cursor)
    return page


@router.post(
    "/tasks",
    response_model=TaskWriteResponse,
    status_code=201,
    dependencies=[Depends(require_writable_vault)],
)
def add_task_endpoint(
    body: AddTaskRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> TaskWriteResponse:
    with (
        _refusals_as_http_errors(),
        rest_change(vault.config.root, caller, "task-add"),
    ):
        note, task = add_task(
            vault.config.root,
            vault.config.daily_note_folder,
            body.date,
            body.text,
            body.heading
            or default_daily_heading(body.date, vault.config.daily_heading),
        )
    sync_note_in_index(vault.index, vault.config.root, note.path)
    record_rest_activity(
        auth_db,
        caller,
        vault.config.name,
        "task-add",
        note.path,
    )
    # The answer holds the whole note.
    record_read(auth_db, caller, rest_channel(caller), vault, note.path)
    return TaskWriteResponse(note=note, task=task, changed=True)


@router.post(
    "/tasks/done",
    response_model=TaskWriteResponse,
    dependencies=[Depends(require_writable_vault)],
)
def set_task_done_endpoint(
    body: SetTaskDoneRequest,
    vault: VaultRuntime = Depends(get_vault),
    caller: Caller = Depends(get_caller),
    auth_db: AccountsStore = Depends(get_auth_db),
) -> TaskWriteResponse:
    action = "task-done" if body.done else "task-undone"
    with _refusals_as_http_errors(), rest_change(vault.config.root, caller, action):
        try:
            note, task, changed = set_task_done(
                vault.config.root,
                body.path,
                body.line,
                body.text,
                done=body.done,
                day=body.date,
                in_progress=bool(body.in_progress),
            )
        except (TaskConflictError, NoteNotFoundError):
            # The index listed the task where it no longer is: bring the
            # note's rows up to date, so the list the client fetches next
            # is right.
            sync_note_in_index(vault.index, vault.config.root, body.path)
            raise
    sync_note_in_index(vault.index, vault.config.root, body.path)
    if changed:
        record_rest_activity(
            auth_db,
            caller,
            vault.config.name,
            action,
            body.path,
        )
    record_read(auth_db, caller, rest_channel(caller), vault, body.path)
    return TaskWriteResponse(note=note, task=task, changed=changed)


@contextmanager
def _refusals_as_http_errors() -> Iterator[None]:
    """A task write's refusals as HTTP errors, with the same statuses and
    messages the notes routes use for the note-level ones."""
    try:
        yield
    except TaskConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except EmptyTaskTextError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except InvalidNotePathError as exc:
        raise HTTPException(
            status_code=400, detail=exc.reason or "Invalid note path"
        ) from exc
    except NoteNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Note not found") from exc
    except InvalidNoteContentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
