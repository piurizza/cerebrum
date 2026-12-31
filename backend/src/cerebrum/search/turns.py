"""A server of one process answers only a few searches at once."""

from __future__ import annotations

import functools
import multiprocessing
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Turns:
    """Lets `most` threads in at once, the others in the order they came. One that
    stays longer than `seconds` no longer counts: it may wait for another program
    or read a lot of the disk, and quick ones needn't wait for that."""

    def __init__(self, most: int, seconds: float) -> None:
        self._most = most
        self._seconds = seconds
        self._lock = threading.Lock()
        self._waiting: deque[threading.Lock] = deque()
        # When each was let in.
        self._inside: dict[threading.Lock, float] = {}

    @contextmanager
    def turn(self) -> Iterator[None]:
        gate = threading.Lock()
        gate.acquire()  # pylint: disable=consider-using-with
        with self._lock:
            self._waiting.append(gate)
            self._let_in()
        # Until the thread that lets this one in releases it.
        while not gate.acquire(timeout=self._seconds):
            with self._lock:
                self._let_in()
        try:
            yield
        finally:
            with self._lock:
                self._inside.pop(gate, None)
                self._let_in()

    def _let_in(self) -> None:
        now = time.monotonic()
        for gate, since in list(self._inside.items()):
            if now - since >= self._seconds:
                del self._inside[gate]
        while self._waiting and len(self._inside) < self._most:
            gate = self._waiting.popleft()
            self._inside[gate] = now
            gate.release()


# A search is mostly Python, which runs one thread at a time, so eight at once took up
# to twice as long as in turns. Two: the reads of a longer one use another core.
_searches = Turns(2, 0.01)


def taking_turns[**P, T](search: Callable[P, T]) -> Callable[P, T]:
    """`search`, that runs when it is its turn among the searches. Not for one that
    another such one calls.

    Not where several processes answer: the busier one is, the more new connections
    go to the others. Taking turns, one stayed free enough to get nearly all."""

    @functools.wraps(search)
    def when_its_turn(*args: P.args, **kwargs: P.kwargs) -> T:
        if multiprocessing.parent_process() is not None:
            return search(*args, **kwargs)
        with _searches.turn():
            return search(*args, **kwargs)

    return when_its_turn
