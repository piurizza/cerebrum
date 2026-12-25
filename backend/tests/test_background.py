"""`run_to_end`: a task that outlives no thread of its own."""

from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest

from cerebrum import runtime_vaults
from cerebrum.background import run_to_end


def _slow(started: threading.Event, ended: list[str]) -> str:
    started.set()
    time.sleep(0.3)
    ended.append("thread")
    return "done"


def test_it_gives_the_result_or_the_error() -> None:
    def boom() -> None:
        raise ValueError("no")

    assert asyncio.run(run_to_end(_slow, threading.Event(), [])) == "done"
    with pytest.raises(ValueError, match="no"):
        asyncio.run(run_to_end(boom))


@pytest.mark.parametrize("times", [1, 3])
def test_a_cancelled_task_waits_for_its_thread(times: int) -> None:
    started, ended = threading.Event(), list[str]()

    async def main() -> None:
        task = asyncio.create_task(run_to_end(_slow, started, ended))
        await asyncio.to_thread(started.wait, 5)
        for _ in range(times):
            task.cancel()
            await asyncio.sleep(0.02)
        with pytest.raises(asyncio.CancelledError):
            await task
        ended.append("task")

    asyncio.run(main())

    assert ended == ["thread", "task"]


def test_a_forced_quit_waits_too() -> None:
    """A second Ctrl+C ends the loop, which cancels all of its tasks."""
    started, ended = threading.Event(), list[str]()

    async def work() -> None:
        try:
            await run_to_end(_slow, started, ended)
        finally:
            ended.append("task")

    async def main() -> None:
        task = asyncio.create_task(work())
        await asyncio.to_thread(started.wait, 5)
        assert not task.done()

    asyncio.run(main())

    assert ended == ["thread", "task"]


def test_a_cancelled_index_build_waits_for_its_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, ended = threading.Event(), list[str]()
    monkeypatch.setattr(
        runtime_vaults, "rebuild_index", lambda *_, **__: _slow(started, ended)
    )
    runtime = MagicMock(removed=True)

    async def main() -> None:
        runtime_vaults.start_indexing(MagicMock(), runtime)
        await asyncio.to_thread(started.wait, 5)
        runtime.index_task.cancel()
        await asyncio.gather(runtime.index_task, return_exceptions=True)
        ended.append("task")

    asyncio.run(main())

    assert ended == ["thread", "task"]
