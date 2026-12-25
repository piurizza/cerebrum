"""Work a background task does in a thread."""

from __future__ import annotations

import asyncio
import contextvars
import functools
from collections.abc import Callable


async def run_to_end[**P, T](
    work: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """`asyncio.to_thread`, but a cancelled task ends only once the thread
    has, however often it is cancelled: cancelling can't stop a thread, and
    shutdown closes the database connection it uses as soon as the task has
    ended. SQLite can crash the process when a connection is closed under a
    running statement."""
    call = functools.partial(contextvars.copy_context().run, work, *args, **kwargs)
    # A future, not a task: a forced quit cancels every task of the loop.
    running = asyncio.get_running_loop().run_in_executor(None, call)
    cancelled: asyncio.CancelledError | None = None
    while not running.done():
        try:
            await asyncio.wait([running])
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        running.exception()  # read, or asyncio warns that nobody did
        raise cancelled
    return running.result()
