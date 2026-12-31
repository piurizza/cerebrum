"""Searches of a server with one process take turns."""

from __future__ import annotations

import asyncio
import inspect
import multiprocessing
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from cerebrum.index.index_file import IndexFile
from cerebrum.search import turns
from cerebrum.search.turns import Turns, taking_turns
from tests.test_mcp_tools import _mcp_server


def _all_at_once(number: int, work: Callable[[int], None]) -> None:
    threads = [threading.Thread(target=work, args=(one,)) for one in range(number)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()


class _Counted:
    """Says how many were in at once."""

    def __init__(self) -> None:
        self.most = self._now = 0
        self._lock = threading.Lock()

    def work(self, _: int = 0) -> None:
        with self._lock:
            self._now += 1
            self.most = max(self.most, self._now)
        time.sleep(0.002)
        with self._lock:
            self._now -= 1


@pytest.mark.parametrize("most", [1, 3])
def test_only_so_many_are_in_at_once(most: int) -> None:
    places, counted = Turns(most, 60), _Counted()

    def work(number: int) -> None:
        with places.turn():
            counted.work(number)

    _all_at_once(20, work)
    assert counted.most == most


def test_they_come_in_the_order_they_asked() -> None:
    places, came = Turns(1, 60), []

    def work(number: int) -> None:
        time.sleep(number * 0.05)
        with places.turn():
            came.append(number)
            if number == 0:
                time.sleep(0.4)

    _all_at_once(5, work)
    assert came == [0, 1, 2, 3, 4]


def test_one_that_takes_long_does_not_keep_the_others_out() -> None:
    places, slow_ends, came = Turns(1, 0.01), threading.Event(), []

    def slow() -> None:
        with places.turn():
            slow_ends.wait(10)
            came.append(-1)

    first = threading.Thread(target=slow)
    first.start()

    def quick(number: int) -> None:
        with places.turn():
            came.append(number)

    _all_at_once(10, quick)
    assert sorted(came) == list(range(10))
    slow_ends.set()
    first.join(10)
    assert came[-1] == -1


def test_one_that_fails_leaves_its_place() -> None:
    places = Turns(1, 60)
    with pytest.raises(ValueError, match="no"), places.turn():
        raise ValueError("no")
    with places.turn():
        pass


@pytest.mark.parametrize(("one_of_several", "most"), [(False, 1), (True, 5)])
def test_only_a_lone_process_takes_turns(
    monkeypatch: pytest.MonkeyPatch, one_of_several: bool, most: int
) -> None:
    monkeypatch.setattr(turns, "_searches", Turns(1, 60))
    parent = object() if one_of_several else None
    monkeypatch.setattr(multiprocessing, "parent_process", lambda: parent)
    together = threading.Barrier(most)

    @taking_turns
    def search(query: str, limit: int = 3) -> str:
        together.wait(10)
        return query * limit

    said: list[str] = []
    _all_at_once(5, lambda number: said.append(search(str(number), limit=2)))
    assert sorted(said) == ["00", "11", "22", "33", "44"]
    # What FastAPI and FastMCP make their arguments of.
    assert list(inspect.signature(search).parameters) == ["query", "limit"]


@pytest.mark.usefixtures("mcp_caller")
def test_every_search_takes_a_turn(
    authenticated_client: TestClient, db: IndexFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = []

    class Counted(Turns):
        @contextmanager
        def turn(self) -> Iterator[None]:
            taken.append(1)
            with super().turn():
                yield

    monkeypatch.setattr(turns, "_searches", Counted(1, 60))
    client = authenticated_client
    assert client.get("/api/search?q=one").is_success
    assert client.get("/api/search-vaults?vault=default&q=one").is_success
    assert client.post("/api/recall", json={"prompt": "one"}).is_success
    assert len(taken) == 3

    async def search() -> None:
        async with Client(_mcp_server(db)) as agent:
            await agent.call_tool("search-notes", {"query": "one"})

    asyncio.run(search())
    assert len(taken) == 4
