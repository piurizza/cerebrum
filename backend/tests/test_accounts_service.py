from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from cerebrum.accounts import service
from cerebrum.accounts.service import (
    NO_PASSWORD_HASH,
    InvalidCredentialError,
    InvalidTokenError,
    User,
    UsernameTakenError,
    WeakPasswordError,
    authenticate,
    has_password,
    register_account,
)
from cerebrum.accounts.throttle import Origin, TooManyAttemptsError
from cerebrum.settings import get_settings

VALID_PASSWORD = "correct horse battery staple"


def _setup_token() -> str:
    return get_settings().auth_setup_token.get_secret_value()


def _user_count(auth_db: sqlite3.Connection) -> int:
    (count,) = auth_db.execute("SELECT COUNT(*) FROM users").fetchone()
    return int(count)


def _bootstrap_admin(auth_db: sqlite3.Connection, username: str = "admin") -> User:
    return asyncio.run(
        register_account(username, VALID_PASSWORD, _setup_token(), auth_db)
    )


def _insert_invite(
    auth_db: sqlite3.Connection,
    token: str,
    created_by: int,
    *,
    expires_at: datetime | None = None,
    consumed: bool = False,
) -> None:
    if expires_at is None:
        expires_at = datetime.now(UTC) + timedelta(hours=1)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with auth_db:
        auth_db.execute(
            """
            INSERT INTO invites
                (token_hash, created_by, expires_at, consumed_at, consumed_by)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                token_hash,
                created_by,
                expires_at.isoformat(),
                datetime.now(UTC).isoformat() if consumed else None,
                created_by if consumed else None,
            ),
        )


def _run_register_in_thread(
    credentials: tuple[str, str, str],
    auth_db: sqlite3.Connection,
    outcomes: list[tuple[str, object]],
    index: int,
) -> None:
    username, password, token = credentials
    try:
        user = asyncio.run(register_account(username, password, token, auth_db))
        outcomes[index] = ("ok", user)
    except Exception as exc:  # noqa: BLE001 -- captured for the test to inspect
        outcomes[index] = ("error", exc)


def test_first_registration_with_correct_setup_token_creates_admin(
    auth_db: sqlite3.Connection,
) -> None:
    user = _bootstrap_admin(auth_db, "alice")

    assert user.is_admin is True
    row = auth_db.execute(
        "SELECT is_admin FROM users WHERE username = 'alice'"
    ).fetchone()
    assert row["is_admin"] == 1


def test_first_registration_with_incorrect_setup_token_fails(
    auth_db: sqlite3.Connection,
) -> None:
    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("alice", VALID_PASSWORD, "wrong-token", auth_db))

    assert _user_count(auth_db) == 0


def test_concurrent_first_registration_only_one_succeeds(
    auth_db: sqlite3.Connection,
) -> None:
    outcomes: list[tuple[str, object]] = [("", None), ("", None)]
    threads = [
        threading.Thread(
            target=_run_register_in_thread,
            args=(("alice", VALID_PASSWORD, _setup_token()), auth_db, outcomes, 0),
        ),
        threading.Thread(
            target=_run_register_in_thread,
            args=(("bob", VALID_PASSWORD, _setup_token()), auth_db, outcomes, 1),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = [outcome[0] for outcome in outcomes]
    assert statuses.count("ok") == 1
    assert statuses.count("error") == 1
    (_, error) = next(outcome for outcome in outcomes if outcome[0] == "error")
    assert isinstance(error, InvalidTokenError)
    assert _user_count(auth_db) == 1

    (winner,) = [outcome[1] for outcome in outcomes if outcome[0] == "ok"]
    assert isinstance(winner, User)
    assert winner.is_admin is True


def test_setup_token_after_account_exists_fails(auth_db: sqlite3.Connection) -> None:
    _bootstrap_admin(auth_db)

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("bob", VALID_PASSWORD, _setup_token(), auth_db))

    assert _user_count(auth_db) == 1


def test_registration_with_no_invite_token_fails(auth_db: sqlite3.Connection) -> None:
    _bootstrap_admin(auth_db)

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("bob", VALID_PASSWORD, "", auth_db))

    assert _user_count(auth_db) == 1


def test_registration_with_unknown_invite_token_fails(
    auth_db: sqlite3.Connection,
) -> None:
    _bootstrap_admin(auth_db)

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("bob", VALID_PASSWORD, "no-such-token", auth_db))

    assert _user_count(auth_db) == 1


def test_registration_with_expired_invite_fails(auth_db: sqlite3.Connection) -> None:
    admin = _bootstrap_admin(auth_db)
    _insert_invite(
        auth_db,
        "expired-token",
        admin.id,
        expires_at=datetime.now(UTC) - timedelta(hours=1),
    )

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("bob", VALID_PASSWORD, "expired-token", auth_db))

    assert _user_count(auth_db) == 1


def test_registration_with_already_consumed_invite_fails(
    auth_db: sqlite3.Connection,
) -> None:
    admin = _bootstrap_admin(auth_db)
    _insert_invite(auth_db, "used-token", admin.id, consumed=True)

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("bob", VALID_PASSWORD, "used-token", auth_db))

    assert _user_count(auth_db) == 1


def test_concurrent_registration_with_same_invite_only_one_succeeds(
    auth_db: sqlite3.Connection,
) -> None:
    admin = _bootstrap_admin(auth_db)
    _insert_invite(auth_db, "shared-token", admin.id)

    outcomes: list[tuple[str, object]] = [("", None), ("", None)]
    threads = [
        threading.Thread(
            target=_run_register_in_thread,
            args=(("carol", VALID_PASSWORD, "shared-token"), auth_db, outcomes, 0),
        ),
        threading.Thread(
            target=_run_register_in_thread,
            args=(("dave", VALID_PASSWORD, "shared-token"), auth_db, outcomes, 1),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = [outcome[0] for outcome in outcomes]
    assert statuses.count("ok") == 1
    assert statuses.count("error") == 1
    (_, error) = next(outcome for outcome in outcomes if outcome[0] == "error")
    assert isinstance(error, InvalidTokenError)
    # admin + exactly one of carol/dave
    assert _user_count(auth_db) == 2


def test_invalid_token_with_taken_username_reports_invalid_token(
    auth_db: sqlite3.Connection,
) -> None:
    _bootstrap_admin(auth_db, "alice")

    with pytest.raises(InvalidTokenError):
        asyncio.run(register_account("alice", VALID_PASSWORD, "no-such-token", auth_db))


def test_valid_token_with_taken_username_fails_with_username_taken(
    auth_db: sqlite3.Connection,
) -> None:
    admin = _bootstrap_admin(auth_db, "alice")
    _insert_invite(auth_db, "invite-token", admin.id)

    with pytest.raises(UsernameTakenError):
        asyncio.run(register_account("alice", VALID_PASSWORD, "invite-token", auth_db))


def test_registration_with_short_password_fails(auth_db: sqlite3.Connection) -> None:
    with pytest.raises(WeakPasswordError):
        asyncio.run(register_account("alice", "short1pw", _setup_token(), auth_db))

    assert _user_count(auth_db) == 0


def test_authenticate_with_correct_credentials_returns_user(
    auth_db: sqlite3.Connection,
) -> None:
    admin = _bootstrap_admin(auth_db, "alice")

    user = asyncio.run(authenticate("alice", VALID_PASSWORD, auth_db))

    assert user.id == admin.id
    assert user.username == "alice"


def test_authenticate_with_wrong_password_fails(auth_db: sqlite3.Connection) -> None:
    _bootstrap_admin(auth_db, "alice")

    with pytest.raises(InvalidCredentialError):
        asyncio.run(authenticate("alice", "totally wrong password", auth_db))


def test_authenticate_with_nonexistent_username_fails(
    auth_db: sqlite3.Connection,
) -> None:
    with pytest.raises(InvalidCredentialError):
        asyncio.run(authenticate("no-such-user", VALID_PASSWORD, auth_db))


def test_authenticate_with_deactivated_account_fails(
    auth_db: sqlite3.Connection,
) -> None:
    _bootstrap_admin(auth_db, "alice")
    with auth_db:
        auth_db.execute("UPDATE users SET is_active = 0 WHERE username = 'alice'")

    with pytest.raises(InvalidCredentialError):
        asyncio.run(authenticate("alice", VALID_PASSWORD, auth_db))


def test_five_wrong_passwords_make_their_address_wait_and_no_other(
    auth_db: sqlite3.Connection,
) -> None:
    _bootstrap_admin(auth_db, "alice")
    for _ in range(5):
        with pytest.raises(InvalidCredentialError):
            asyncio.run(
                authenticate("alice", "wrong", auth_db, origin=Origin("192.0.2.1"))
            )

    # Even the right password waits there. Its owner signs in from elsewhere.
    with pytest.raises(TooManyAttemptsError):
        asyncio.run(
            authenticate("alice", VALID_PASSWORD, auth_db, origin=Origin("192.0.2.1"))
        )
    user = asyncio.run(
        authenticate("alice", VALID_PASSWORD, auth_db, origin=Origin("192.0.2.2"))
    )
    assert user.username == "alice"


def test_an_unknown_username_waits_like_a_known_one(
    auth_db: sqlite3.Connection,
) -> None:
    for _ in range(5):
        with pytest.raises(InvalidCredentialError):
            asyncio.run(authenticate("nobody", "wrong", auth_db))
    with pytest.raises(TooManyAttemptsError):
        asyncio.run(authenticate("nobody", "wrong", auth_db))


def test_many_attempts_at_once_get_no_more_tries(
    auth_db: sqlite3.Connection,
) -> None:
    """An attempt is counted before its password is checked, which takes a
    while: else twenty at once would all pass before the first is wrong."""
    _bootstrap_admin(auth_db, "alice")
    outcomes: list[Exception] = []

    def attempt() -> None:
        try:
            asyncio.run(authenticate("alice", "wrong password", auth_db))
        except (InvalidCredentialError, TooManyAttemptsError) as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(outcomes) == 20
    assert sum(isinstance(one, InvalidCredentialError) for one in outcomes) == 5


def test_signing_in_forgets_the_wrong_passwords_before_it(
    auth_db: sqlite3.Connection,
) -> None:
    _bootstrap_admin(auth_db, "alice")
    for _ in range(3):
        for _ in range(4):
            with pytest.raises(InvalidCredentialError):
                asyncio.run(authenticate("alice", "wrong password", auth_db))
        assert asyncio.run(authenticate("alice", VALID_PASSWORD, auth_db))


def test_waiting_for_one_account_does_not_hold_up_another(
    auth_db: sqlite3.Connection,
) -> None:
    admin = _bootstrap_admin(auth_db, "alice")
    _insert_invite(auth_db, "invite-token", admin.id)
    asyncio.run(register_account("bob", VALID_PASSWORD, "invite-token", auth_db))

    for _ in range(5):
        with pytest.raises(InvalidCredentialError):
            asyncio.run(authenticate("alice", "wrong password", auth_db))

    user = asyncio.run(authenticate("bob", VALID_PASSWORD, auth_db))
    assert user.username == "bob"


def _make_password_less(auth_db: sqlite3.Connection, username: str) -> None:
    with auth_db:
        auth_db.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (NO_PASSWORD_HASH, username),
        )


def test_no_password_sentinel_is_not_an_argon2_hash() -> None:
    assert not NO_PASSWORD_HASH.startswith("$argon2")
    assert has_password(NO_PASSWORD_HASH) is False


def test_has_password_is_true_for_a_real_hash(auth_db: sqlite3.Connection) -> None:
    _bootstrap_admin(auth_db, "alice")
    row = auth_db.execute(
        "SELECT password_hash FROM users WHERE username = 'alice'"
    ).fetchone()

    assert has_password(row["password_hash"]) is True


@pytest.mark.parametrize("password", [VALID_PASSWORD, NO_PASSWORD_HASH, ""])
def test_authenticate_password_less_account_fails(
    auth_db: sqlite3.Connection, password: str
) -> None:
    # Whatever is typed -- including the sentinel string itself -- a
    # password-less account never authenticates by password.
    _bootstrap_admin(auth_db, "alice")
    _make_password_less(auth_db, "alice")

    with pytest.raises(InvalidCredentialError):
        asyncio.run(authenticate("alice", password, auth_db))


def test_authenticate_password_less_account_still_pays_the_argon2_cost(
    auth_db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timing parity: the sentinel short-circuits nothing -- one dummy
    Argon2 verify still runs, like a wrong password would."""
    _bootstrap_admin(auth_db, "alice")
    _make_password_less(auth_db, "alice")

    verified_hashes: list[str] = []

    real_hasher = service._password_hasher  # pylint: disable=protected-access

    class RecordingHasher:  # pylint: disable=too-few-public-methods
        def verify(self, hash_: str | bytes, password: str | bytes) -> Literal[True]:
            verified_hashes.append(str(hash_))
            return real_hasher.verify(hash_, password)

    monkeypatch.setattr(service, "_password_hasher", RecordingHasher())

    with pytest.raises(InvalidCredentialError):
        asyncio.run(authenticate("alice", VALID_PASSWORD, auth_db))

    assert verified_hashes == [
        service._DUMMY_PASSWORD_HASH  # pylint: disable=protected-access
    ]
