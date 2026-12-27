"""Waiting after wrong passwords (`accounts/throttle.py`), and where a request
came from."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi import Request

from cerebrum.accounts import throttle
from cerebrum.accounts.throttle import Allowance, Origin, Throttle, TooManyAttemptsError
from cerebrum.api.deps import client_address, sign_in_origin
from cerebrum.auth_db import AccountsStore
from tests.accounts_sql import run
from tests.postgres_support import connect_accounts


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2027, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture(name="clock")
def _clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(throttle, "_now", clock)
    return clock


class Tested:
    """A `Throttle` with a block of its own for each step."""

    def __init__(self, auth_db: AccountsStore, **allowance: int) -> None:
        self._auth_db = auth_db
        self._allowance = Allowance(**allowance)

    def begin(self, who: str = "k") -> None:
        with self._auth_db.writing() as conn:
            Throttle(conn, (who,), self._allowance).begin()

    def forgive(self, who: str = "k", *, everything: bool = False) -> None:
        with self._auth_db.writing() as conn:
            Throttle(conn, (who,), self._allowance).forgive(everything=everything)

    def wait(self) -> int:
        with pytest.raises(TooManyAttemptsError) as raised:
            self.begin()
        return raised.value.wait


def test_the_wait_doubles_up_to_the_longest_and_is_then_forgotten(
    auth_db: AccountsStore, clock: Clock
) -> None:
    tested = Tested(auth_db, free=2, longest_wait=30, remembered=900)
    tested.begin()
    tested.begin()
    waits = []
    for _ in range(5):
        waits.append(tested.wait())
        clock.wait(waits[-1])
        tested.begin()
    assert waits == [5, 10, 20, 30, 30]
    tested.begin("another")
    clock.wait(15 * 60 + 1)
    tested.begin()
    tested.begin()


def test_an_attempt_refused_for_waiting_does_not_lengthen_the_wait(
    auth_db: AccountsStore, clock: Clock
) -> None:
    tested = Tested(auth_db, free=1, longest_wait=100, remembered=900)
    tested.begin()
    for _ in range(10):
        assert tested.wait() <= 6
    clock.wait(5)
    tested.begin()


def test_forgiving_takes_back_one_or_all(auth_db: AccountsStore, clock: Clock) -> None:
    tested = Tested(auth_db, free=2, longest_wait=100, remembered=900)
    tested.begin()
    clock.wait(1)
    tested.begin()
    tested.forgive()
    tested.begin()
    assert tested.wait() == 5
    tested.forgive(everything=True)
    tested.begin()
    tested.forgive("never seen")


def test_a_right_one_does_not_start_the_wait_again(
    auth_db: AccountsStore, clock: Clock
) -> None:
    tested = Tested(auth_db, free=1, longest_wait=100, remembered=900)
    for _ in range(2):
        tested.begin()
        clock.wait(20)
    tested.begin()
    tested.forgive()
    tested.begin()


def test_what_is_forgotten_is_not_kept(auth_db: AccountsStore, clock: Clock) -> None:
    tested = Tested(auth_db, free=1, longest_wait=100, remembered=900)
    for number in range(50):
        tested.begin(str(number))
    clock.wait(901)
    tested.begin()
    assert len(run(auth_db, "SELECT 1 FROM wrong_passwords").fetchall()) == 1


def test_a_clock_put_back_does_not_make_the_wait_longer(
    auth_db: AccountsStore, clock: Clock
) -> None:
    tested = Tested(auth_db, free=1, longest_wait=100, remembered=900)
    tested.begin()
    clock.wait(-3600)
    # One goes through, and the wait is what it always is.
    tested.begin()
    assert tested.wait() == 10
    clock.wait(10)
    tested.begin()


def test_a_refusal_for_the_address_does_not_count_for_the_account(
    auth_db: AccountsStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowance = Allowance(free=6, longest_wait=60, remembered=900)
    monkeypatch.setattr(throttle, "_BY_ADDRESS", allowance)
    here = Origin("192.0.2.1")
    for _ in range(5):
        throttle.begin_sign_in(auth_db, here, "own")
    clock.wait(5)
    throttle.begin_sign_in(auth_db, here, "another")
    with pytest.raises(TooManyAttemptsError) as raised:
        throttle.begin_sign_in(auth_db, here, "own")
    assert raised.value.wait == 5
    clock.wait(5)
    throttle.begin_sign_in(auth_db, here, "own")


def test_confirming_counts_together_too(auth_db: AccountsStore) -> None:
    servers = [auth_db, connect_accounts()]
    for number in range(5):
        throttle.begin_confirming(servers[number % 2], 1)
    for server in servers:
        with pytest.raises(TooManyAttemptsError):
            throttle.begin_confirming(server, 1)
    throttle.begin_confirming(auth_db, 2)


def test_who_has_to_wait_waits_for_no_writer(auth_db: AccountsStore) -> None:
    here = Origin("192.0.2.1")
    for _ in range(5):
        throttle.begin_sign_in(auth_db, here, "own")
    with connect_accounts().writing(), pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(auth_db, here, "own")


def test_a_reset_password_stays_when_the_wrong_ones_cannot_be_forgotten(
    auth_db: AccountsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone() -> None:
        raise psycopg.OperationalError("the database is gone")

    monkeypatch.setattr(auth_db, "writing", gone)
    throttle.forget_account(auth_db, Origin("192.0.2.1"), "own")


def test_several_servers_count_together(
    auth_db: AccountsStore,
) -> None:
    """Guesses at the same moment, at two servers with one database."""
    servers = [auth_db, connect_accounts()]

    def guess(number: int) -> bool:
        try:
            throttle.begin_sign_in(servers[number % 2], Origin("192.0.2.1"), "own")
        except TooManyAttemptsError:
            return False
        return True

    with ThreadPoolExecutor(8) as threads:
        assert sum(threads.map(guess, range(40))) == 5


def test_people_behind_an_unknown_proxy_wait_for_their_account_only(
    auth_db: AccountsStore,
) -> None:
    proxy = Origin("172.17.0.1", is_shared=True)
    for number in range(60):
        throttle.begin_sign_in(auth_db, proxy, f"user{number}")
    for _ in range(5):
        throttle.begin_sign_in(auth_db, proxy, "guessed")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(auth_db, proxy, "guessed")
    throttle.begin_sign_in(auth_db, proxy, "own")


@pytest.mark.parametrize(
    ("real", "peer", "forwarded", "shared"),
    [
        # Nobody in front, and a proxy nobody named.
        ("172.17.0.1", "172.17.0.1", None, False),
        ("172.17.0.1", "172.17.0.1", "198.51.100.7", True),
        # A named one, for somebody on the internet and on the same network.
        ("198.51.100.7", "172.17.0.1", "198.51.100.7", False),
        ("192.168.1.5", "172.17.0.1", "192.168.1.5", False),
        # Somebody on the internet who sends the header.
        ("8.8.8.8", "8.8.8.8", "1.1.1.1", False),
    ],
)
def test_a_proxy_nobody_named_is_noticed(
    real: str, peer: str, forwarded: str | None, shared: bool
) -> None:
    headers = [(b"x-real-ip", real.encode()), (b"x-cerebrum-peer", peer.encode())]
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode()))
    request = Request({"type": "http", "headers": headers, "client": ("10.0.0.9", 1)})
    assert sign_in_origin(request) == Origin(real, shared)


def test_one_address_guessing_at_many_accounts_has_to_wait(
    auth_db: AccountsStore,
) -> None:
    for number in range(50):
        throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), f"user{number}")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), "another")
    throttle.begin_sign_in(auth_db, Origin("192.0.2.2"), "another")


def test_signing_in_does_not_wipe_out_guesses_at_others(
    auth_db: AccountsStore,
) -> None:
    for number in range(49):
        throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), f"user{number}")
    for _ in range(3):
        throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), "own")
        throttle.end_sign_in(auth_db, Origin("192.0.2.1"), "own")
    throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), "last")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(auth_db, Origin("192.0.2.1"), "own")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "10.0.0.9"),
        ("192.0.2.1", "192.0.2.1"),
        ("not an address", "10.0.0.9"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("::ffff:192.0.2.1", "::ffff:192.0.2.1"),
    ],
)
def test_client_address(header: str | None, expected: str) -> None:
    headers = [] if header is None else [(b"x-real-ip", header.encode())]
    request = Request(
        {"type": "http", "headers": headers, "client": ("10.0.0.9", 1234)}
    )
    assert client_address(request) == expected
