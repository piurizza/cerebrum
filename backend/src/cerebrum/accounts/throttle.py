"""Slowing down whoever keeps getting a password wrong.

The wait is for whoever guesses, not for the account: a lock on the account
would let anyone who knows a username keep its owner out. It grows with every
further wrong password and is forgotten after a while without one. Counted in the
database, for every server process together, and a restart is no way in."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cerebrum.auth_db import AccountsStore, Connection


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

    def wait_after(self, count: int) -> int:
        beyond = count - self.free
        if beyond < 0:
            return 0
        # Bounded, as a power of two grows past any wait at once.
        return min(self.first_wait << min(beyond, 20), self.longest_wait)


class TooManyAttemptsError(Exception):
    """Too many wrong passwords; `wait` is how many seconds are left."""

    def __init__(self, wait: int) -> None:
        super().__init__(f"try again in {wait} seconds")
        self.wait = wait


@dataclass(frozen=True)
class Throttle:
    """The wrong passwords of one person, address or account, in a `writing()` block
    of the accounts database: what is counted there, nobody else counts meanwhile."""

    conn: Connection
    who: tuple[str, ...]
    allowance: Allowance

    @property
    def _key(self) -> bytes:
        # A digest, as anyone can send a name of any length to be kept here.
        return hashlib.sha256("\0".join(self.who).encode()).digest()

    def left(self) -> int:
        """How many seconds there are to wait; counts nothing."""
        now = _now()
        known = self.conn.execute(
            "SELECT count, last FROM wrong_passwords"
            " WHERE key = %s AND forgotten_at > %s",
            (self._key, now),
        ).fetchone()
        if known is None:
            return 0
        wait = self.allowance.wait_after(known["count"])
        left = (known["last"] - now).total_seconds() + wait
        # Never more, should the clock have been put back.
        return int(min(left, wait - 1)) + 1 if left > 0 else 0

    def begin(self) -> None:
        """Count an attempt as wrong until `forgive` says otherwise, so that
        many at once don't all pass before the first is found wrong. Raises
        `TooManyAttemptsError`, and counts nothing, while there is a wait."""
        if left := self.left():
            raise TooManyAttemptsError(left)
        now = _now()
        self.conn.execute(
            "DELETE FROM wrong_passwords WHERE forgotten_at <= %s", (now,)
        )
        self.conn.execute(
            "INSERT INTO wrong_passwords AS w (key, count, last, before, forgotten_at)"
            " VALUES (%s, 1, %s, %s, %s) ON CONFLICT (key) DO UPDATE SET"
            " count = w.count + 1, last = excluded.last, before = w.last,"
            " forgotten_at = excluded.forgotten_at",
            (self._key, now, now, self._forgotten(now)),
        )

    def forgive(self, *, everything: bool = False) -> None:
        """The last attempt was right, or `everything` before it is too."""
        self.conn.execute(
            "DELETE FROM wrong_passwords WHERE key = %s AND (count <= 1 OR %s)",
            (self._key, everything),
        )
        self.conn.execute(
            "UPDATE wrong_passwords SET count = count - 1, last = before,"
            " forgotten_at = before + %s WHERE key = %s",
            (timedelta(seconds=self.allowance.remembered), self._key),
        )

    def _forgotten(self, last: datetime) -> datetime:
        return last + timedelta(seconds=self.allowance.remembered)


def _now() -> datetime:
    return datetime.now(UTC)


# One address at one account: a person's own mistakes, or someone guessing.
_BY_ACCOUNT = Allowance(free=5, longest_wait=15 * 60, remembered=60 * 60)
# One address at any account. Kinder, as many people can share an address.
_BY_ADDRESS = Allowance(free=50, longest_wait=60, remembered=15 * 60)
# A signed-in account asked for its password again.
_CONFIRMING = Allowance(free=5, longest_wait=15 * 60, remembered=60 * 60)


@dataclass(frozen=True)
class Origin:
    """Where a sign-in came from. `is_shared`: at a proxy that hides whose
    request it is, so the address stands for everyone."""

    address: str = ""
    is_shared: bool = False


UNKNOWN_ORIGIN = Origin()


def _by_account(conn: Connection, origin: Origin, username: str) -> Throttle:
    return Throttle(conn, ("account", origin.address, username), _BY_ACCOUNT)


def _by_address(conn: Connection, origin: Origin) -> Throttle:
    return Throttle(conn, ("address", origin.address), _BY_ADDRESS)


def _confirming(conn: Connection, user_id: int) -> Throttle:
    return Throttle(conn, ("confirming", str(user_id)), _CONFIRMING)


def begin_sign_in(auth_db: AccountsStore, origin: Origin, username: str) -> None:
    """Before a password is checked. See `Throttle.begin`. A shared address
    doesn't wait for guesses at any account: one stranger would keep everybody
    out."""
    with auth_db.writing() as conn:
        by_account = _by_account(conn, origin, username)
        by_address = None if origin.is_shared else _by_address(conn, origin)
        # Both asked before either counts: a refusal must not lengthen the
        # other's wait.
        if left := max(by_account.left(), by_address.left() if by_address else 0):
            raise TooManyAttemptsError(left)
        by_account.begin()
        if by_address:
            by_address.begin()


def end_sign_in(auth_db: AccountsStore, origin: Origin, username: str) -> None:
    """The password was right. The address keeps its other mistakes: an
    account of one's own would else wipe out the guesses at others."""
    with auth_db.writing() as conn:
        _by_account(conn, origin, username).forgive(everything=True)
        if not origin.is_shared:
            _by_address(conn, origin).forgive()


def forget_account(auth_db: AccountsStore, origin: Origin, username: str) -> None:
    """The account has a new password: the wrong ones from here were of the old."""
    with auth_db.writing() as conn:
        _by_account(conn, origin, username).forgive(everything=True)


def begin_confirming(auth_db: AccountsStore, user_id: int) -> None:
    with auth_db.writing() as conn:
        _confirming(conn, user_id).begin()


def end_confirming(auth_db: AccountsStore, user_id: int) -> None:
    with auth_db.writing() as conn:
        _confirming(conn, user_id).forgive()
