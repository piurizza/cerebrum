"""Waiting after wrong passwords (`accounts/throttle.py`), and where a request
came from."""

from __future__ import annotations

import pytest
from fastapi import Request

from cerebrum.accounts import throttle
from cerebrum.accounts.throttle import Allowance, Origin, Throttle, TooManyAttemptsError
from cerebrum.api.deps import client_address, sign_in_origin


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(name="clock")
def _clock() -> Clock:
    return Clock()


def _wait(tested: Throttle, key: str = "k") -> int:
    with pytest.raises(TooManyAttemptsError) as raised:
        tested.begin(key)
    return raised.value.wait


def test_the_wait_doubles_up_to_the_longest_and_is_then_forgotten(
    clock: Clock,
) -> None:
    tested = Throttle(Allowance(free=2, longest_wait=30, remembered=900), now=clock)
    tested.begin("k")
    tested.begin("k")
    waits = []
    for _ in range(5):
        waits.append(_wait(tested))
        clock.now += waits[-1]
        tested.begin("k")
    assert waits == [6, 11, 21, 31, 31]
    tested.begin("another")
    clock.now += 15 * 60 + 1
    tested.begin("k")
    tested.begin("k")


def test_an_attempt_refused_for_waiting_does_not_lengthen_the_wait(
    clock: Clock,
) -> None:
    tested = Throttle(Allowance(free=1, longest_wait=100, remembered=900), now=clock)
    tested.begin("k")
    for _ in range(10):
        assert _wait(tested) <= 6
    clock.now += 5
    tested.begin("k")


def test_forgiving_takes_back_one_or_all(clock: Clock) -> None:
    tested = Throttle(Allowance(free=2, longest_wait=100, remembered=900), now=clock)
    tested.begin("k")
    tested.begin("k")
    tested.forgive("k")
    tested.begin("k")
    _wait(tested)
    tested.forgive("k", everything=True)
    tested.begin("k")
    tested.forgive("never seen")


def test_a_right_one_does_not_start_the_wait_again(clock: Clock) -> None:
    tested = Throttle(Allowance(free=1, longest_wait=100, remembered=900), now=clock)
    for _ in range(2):
        tested.begin("k")
        clock.now += 20
    tested.begin("k")
    tested.forgive("k")
    tested.begin("k")


def test_what_is_forgotten_is_not_kept(clock: Clock) -> None:
    tested = Throttle(Allowance(free=1, longest_wait=100, remembered=900), now=clock)
    for number in range(50):
        tested.begin(number)
    clock.now += 901
    tested.begin("k")
    assert list(tested._counts) == ["k"]  # pylint: disable=protected-access


def test_a_refusal_for_the_address_does_not_count_for_the_account(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, allowance in (
        ("_BY_ACCOUNT", Allowance(free=5, longest_wait=900, remembered=3600)),
        ("_BY_ADDRESS", Allowance(free=6, longest_wait=60, remembered=900)),
    ):
        monkeypatch.setattr(throttle, name, Throttle(allowance, now=clock))
    here = Origin("192.0.2.1")
    for _ in range(5):
        throttle.begin_sign_in(here, "own")
    clock.now += 6
    throttle.begin_sign_in(here, "another")
    with pytest.raises(TooManyAttemptsError) as raised:
        throttle.begin_sign_in(here, "own")
    assert raised.value.wait == 6
    clock.now += 6
    throttle.begin_sign_in(here, "own")


def test_people_behind_an_unknown_proxy_wait_for_their_account_only() -> None:
    proxy = Origin("172.17.0.1", is_shared=True)
    for number in range(60):
        throttle.begin_sign_in(proxy, f"user{number}")
    for _ in range(5):
        throttle.begin_sign_in(proxy, "guessed")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(proxy, "guessed")
    throttle.begin_sign_in(proxy, "own")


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


def test_one_address_guessing_at_many_accounts_has_to_wait() -> None:
    for number in range(50):
        throttle.begin_sign_in(Origin("192.0.2.1"), f"user{number}")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(Origin("192.0.2.1"), "another")
    throttle.begin_sign_in(Origin("192.0.2.2"), "another")


def test_signing_in_does_not_wipe_out_guesses_at_others() -> None:
    for number in range(49):
        throttle.begin_sign_in(Origin("192.0.2.1"), f"user{number}")
    for _ in range(3):
        throttle.begin_sign_in(Origin("192.0.2.1"), "own")
        throttle.end_sign_in(Origin("192.0.2.1"), "own")
    throttle.begin_sign_in(Origin("192.0.2.1"), "last")
    with pytest.raises(TooManyAttemptsError):
        throttle.begin_sign_in(Origin("192.0.2.1"), "own")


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
