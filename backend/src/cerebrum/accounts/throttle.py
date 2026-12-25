"""Slowing down whoever keeps getting a password wrong.

The wait is for whoever guesses, not for the account: a lock on the account
would let anyone who knows a username keep its owner out. It grows with every
further wrong password and is forgotten after a while without one. Kept in
memory: one process serves the app, and a restart is no way in."""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass

_MOST_KEPT = 10_000


@dataclass(frozen=True)
class Allowance:
    """How many wrong passwords go without a wait, and the longest wait. It
    starts at `first_wait` seconds and doubles. All are forgotten
    `remembered` seconds after the last one: longer than any wait, or sitting
    one out would give the free ones again."""

    free: int
    longest_wait: int
    remembered: int
    first_wait: int = 5


class TooManyAttemptsError(Exception):
    """Too many wrong passwords; `wait` is how many seconds are left."""

    def __init__(self, wait: int) -> None:
        super().__init__(f"try again in {wait} seconds")
        self.wait = wait


@dataclass(frozen=True)
class _Mistakes:
    count: int = 0
    last: float = 0.0
    # When the one before the last was, to take the last back.
    before: float = 0.0


class Throttle:
    """Wrong passwords counted by a key."""

    def __init__(
        self, allowance: Allowance, now: Callable[[], float] = time.monotonic
    ) -> None:
        self._allowance = allowance
        self._now = now
        # The last one made at the end.
        self._counts: OrderedDict[Hashable, _Mistakes] = OrderedDict()
        self._lock = threading.Lock()

    def left(self, key: Hashable) -> int:
        """How many seconds `key` has to wait; counts nothing."""
        with self._lock:
            return self._left(self._known(key))

    def _known(self, key: Hashable) -> _Mistakes:
        known = self._counts.get(key, _Mistakes())
        if self._now() - known.last > self._allowance.remembered:
            return _Mistakes()
        return known

    def _left(self, known: _Mistakes) -> int:
        left = known.last + self._wait_after(known.count) - self._now()
        return int(left) + 1 if known.count and left > 0 else 0

    def begin(self, key: Hashable) -> None:
        """Count an attempt as wrong until `forgive` says otherwise, so that
        many at once don't all pass before the first is found wrong. Raises
        `TooManyAttemptsError`, and counts nothing, while `key` has to wait."""
        with self._lock:
            known = self._known(key)
            if left := self._left(known):
                raise TooManyAttemptsError(left)
            now = self._now()
            self._counts[key] = _Mistakes(known.count + 1, now, known.last)
            self._counts.move_to_end(key)
            while len(self._counts) > _MOST_KEPT or self._is_first_forgotten(now):
                self._counts.popitem(last=False)

    def _is_first_forgotten(self, now: float) -> bool:
        first = next(iter(self._counts.values()))
        return now - first.last > self._allowance.remembered

    def forgive(self, key: Hashable, *, everything: bool = False) -> None:
        """The last attempt was right, or `everything` before it is too."""
        with self._lock:
            known = self._counts.get(key, _Mistakes())
            if known.count <= 1 or everything:
                self._counts.pop(key, None)
            else:
                self._counts[key] = _Mistakes(
                    known.count - 1, known.before, known.before
                )

    def clear(self) -> None:
        with self._lock:
            self._counts.clear()

    def _wait_after(self, count: int) -> int:
        beyond = count - self._allowance.free
        if beyond < 0:
            return 0
        # Bounded, as a power of two grows past any wait at once.
        doubled = self._allowance.first_wait << min(beyond, 20)
        return min(doubled, self._allowance.longest_wait)


# One address at one account: a person's own mistakes, or someone guessing.
_BY_ACCOUNT = Throttle(Allowance(free=5, longest_wait=15 * 60, remembered=60 * 60))
# One address at any account. Kinder, as many people can share an address.
_BY_ADDRESS = Throttle(Allowance(free=50, longest_wait=60, remembered=15 * 60))
# A signed-in account asked for its password again.
_CONFIRMING = Throttle(Allowance(free=5, longest_wait=15 * 60, remembered=60 * 60))


_signing_in = threading.Lock()


@dataclass(frozen=True)
class Origin:
    """Where a sign-in came from. `is_shared`: at a proxy that hides whose
    request it is, so the address stands for everyone."""

    address: str = ""
    is_shared: bool = False


UNKNOWN_ORIGIN = Origin()


def _account_key(origin: Origin, username: str) -> Hashable:
    # A digest, as anyone can send a name of any length to be kept here.
    return origin.address, hashlib.sha256(username.encode()).digest()


def begin_sign_in(origin: Origin, username: str) -> None:
    """Before a password is checked. See `Throttle.begin`. A shared address
    doesn't wait for guesses at any account: one stranger would keep everybody
    out."""
    account = _account_key(origin, username)
    with _signing_in:
        by_address = 0 if origin.is_shared else _BY_ADDRESS.left(origin.address)
        # Both asked before either counts: a refusal must not lengthen the
        # other's wait.
        if left := max(by_address, _BY_ACCOUNT.left(account)):
            raise TooManyAttemptsError(left)
        _BY_ACCOUNT.begin(account)
        if not origin.is_shared:
            _BY_ADDRESS.begin(origin.address)


def end_sign_in(origin: Origin, username: str) -> None:
    """The password was right. The address keeps its other mistakes: an
    account of one's own would else wipe out the guesses at others."""
    _BY_ACCOUNT.forgive(_account_key(origin, username), everything=True)
    if not origin.is_shared:
        _BY_ADDRESS.forgive(origin.address)


def forget_account(origin: Origin, username: str) -> None:
    """The account has a new password: the wrong ones from here were of the old."""
    _BY_ACCOUNT.forgive(_account_key(origin, username), everything=True)


def begin_confirming(user_id: int) -> None:
    _CONFIRMING.begin(user_id)


def end_confirming(user_id: int) -> None:
    _CONFIRMING.forgive(user_id)


def forget_all() -> None:
    """For a test: nobody made a mistake."""
    for throttle in (_BY_ACCOUNT, _BY_ADDRESS, _CONFIRMING):
        throttle.clear()
