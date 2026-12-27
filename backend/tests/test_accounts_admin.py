from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import pytest

from cerebrum.accounts.admin import create_invite, deactivate_account, list_accounts
from cerebrum.accounts.service import (
    NO_PASSWORD_HASH,
    ForbiddenError,
    InvalidTokenError,
    User,
    register_account,
)
from cerebrum.accounts.sessions import issue_session
from cerebrum.accounts.tokens import create_api_token
from cerebrum.auth import AuthenticationError, verify_credential
from cerebrum.auth_db import AccountsStore, Connection
from cerebrum.settings import get_settings
from tests.accounts_sql import run

VALID_PASSWORD = "correct horse battery staple"


def _bootstrap_admin(auth_db: AccountsStore, username: str = "admin") -> User:
    setup_token = get_settings().auth_setup_token.get_secret_value()
    return register_account(username, VALID_PASSWORD, setup_token, auth_db)


def _register_via_invite(auth_db: AccountsStore, admin: User, username: str) -> User:
    """Registers a genuinely non-admin account through the real
    admin-generated-invite path this unit adds -- `create_invite()`
    followed by `register_account()`, rather than inserting a row
    directly (as older test files do, since invite generation didn't
    exist for them yet)."""
    token = create_invite(admin.id, auth_db)
    return register_account(username, VALID_PASSWORD, token, auth_db)


class _FailAfterNCalls:
    """A connection whose `fail_on_call`th statement fails."""

    def __init__(self, real: Connection, fail_on_call: int) -> None:
        self._real = real
        self._fail_on_call = fail_on_call
        self._call_count = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self._call_count += 1
        if self._call_count == self._fail_on_call:
            raise RuntimeError("simulated failure mid-cascade")
        return self._real.execute(*args, **kwargs)


class _FailingStore(AccountsStore):
    def __init__(self, real: AccountsStore, fail_on_call: int) -> None:
        super().__init__(real._pool)  # pylint: disable=protected-access
        self._fail_on_call = fail_on_call

    @contextmanager
    def writing(self, *, however_long: bool = False) -> Iterator[Connection]:
        # pylint: disable-next=contextmanager-generator-missing-cleanup
        with super().writing(however_long=however_long) as conn:
            yield cast(Connection, _FailAfterNCalls(conn, self._fail_on_call))


def test_create_invite_returns_plaintext_and_stores_only_a_hash(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)

    token = create_invite(admin.id, auth_db)

    row = run(
        auth_db, "SELECT token_hash, created_by, consumed_at FROM invites"
    ).fetchone()
    assert row is not None
    assert row["token_hash"] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert row["token_hash"] != token
    assert row["created_by"] == admin.id
    assert row["consumed_at"] is None


def test_admin_generated_invite_is_usable_exactly_once_for_registration(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)
    token = create_invite(admin.id, auth_db)

    user = register_account("carol", VALID_PASSWORD, token, auth_db)
    assert user.username == "carol"
    assert user.is_admin is False

    with pytest.raises(InvalidTokenError):
        register_account("dave", VALID_PASSWORD, token, auth_db)


def test_deactivate_account_revokes_session_and_api_tokens_on_next_use(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)
    target = _register_via_invite(auth_db, admin, "target")
    access_token, _ = issue_session(target, auth_db)
    api_token_1, _ = create_api_token(target.id, "phone", auth_db)
    api_token_2, _ = create_api_token(target.id, "laptop", auth_db)

    deactivate_account(admin.id, target.id, auth_db)

    with pytest.raises(AuthenticationError):
        asyncio.run(verify_credential(access_token, auth_db))
    with pytest.raises(AuthenticationError):
        asyncio.run(verify_credential(api_token_1, auth_db))
    with pytest.raises(AuthenticationError):
        asyncio.run(verify_credential(api_token_2, auth_db))

    refresh_row = run(
        auth_db,
        "SELECT revoked_at FROM refresh_tokens WHERE user_id = %s",
        (target.id,),
    ).fetchone()
    assert refresh_row["revoked_at"] is not None
    api_token_rows = run(
        auth_db, "SELECT revoked_at FROM api_tokens WHERE user_id = %s", (target.id,)
    ).fetchall()
    assert len(api_token_rows) == 2
    assert all(row["revoked_at"] is not None for row in api_token_rows)


def test_deactivate_account_failure_mid_cascade_leaves_no_partial_state(
    auth_db: AccountsStore,
) -> None:
    """A broken (non-atomic) implementation -- e.g. three separate
    `writing()` blocks instead of one -- would have
    already committed the `users.is_active = false` update, and possibly the
    `refresh_tokens` revocation too, by the time a failure hits the third
    statement: those earlier statements would each have been in their own
    already-committed transaction. This test fails that broken version
    (`is_active` would read back `0`, and the refresh token would already
    be revoked) and passes only for an implementation that wraps all three
    statements in one transaction, so a failure on the third rolls the
    first two back with it.
    """
    admin = _bootstrap_admin(auth_db)
    target = _register_via_invite(auth_db, admin, "target")
    issue_session(target, auth_db)
    create_api_token(target.id, "phone", auth_db)

    # Fails on the 3rd `execute()` call inside `deactivate_account` --
    # i.e. after the `users` and `refresh_tokens` UPDATEs have already run
    # (but not yet committed), right before the `api_tokens` UPDATE.
    failing = _FailingStore(auth_db, fail_on_call=3)

    with pytest.raises(RuntimeError, match="simulated failure mid-cascade"):
        deactivate_account(admin.id, target.id, failing)

    user_row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (target.id,)
    ).fetchone()
    assert user_row["is_active"] == 1, "users.is_active must roll back too"

    refresh_row = run(
        auth_db,
        "SELECT revoked_at FROM refresh_tokens WHERE user_id = %s",
        (target.id,),
    ).fetchone()
    assert refresh_row["revoked_at"] is None, "refresh token revocation must roll back"

    api_token_row = run(
        auth_db, "SELECT revoked_at FROM api_tokens WHERE user_id = %s", (target.id,)
    ).fetchone()
    assert api_token_row["revoked_at"] is None


def test_deactivating_one_account_does_not_affect_another(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)
    target = _register_via_invite(auth_db, admin, "target")
    bystander = _register_via_invite(auth_db, admin, "bystander")
    bystander_access_token, _ = issue_session(bystander, auth_db)
    bystander_api_token, _ = create_api_token(bystander.id, "phone", auth_db)

    deactivate_account(admin.id, target.id, auth_db)

    assert asyncio.run(
        verify_credential(bystander_access_token, auth_db)
    ).user_id == str(bystander.id)
    assert asyncio.run(verify_credential(bystander_api_token, auth_db)).user_id == str(
        bystander.id
    )
    bystander_row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (bystander.id,)
    ).fetchone()
    assert bystander_row["is_active"] == 1


def test_admin_cannot_deactivate_their_own_account(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)

    with pytest.raises(ForbiddenError):
        deactivate_account(admin.id, admin.id, auth_db)

    row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (admin.id,)
    ).fetchone()
    assert row["is_active"] == 1


def _make_password_less_admin(auth_db: AccountsStore, user: User) -> None:
    """What an admin created through the OpenID Connect provider looks
    like: admin, no usable password."""
    run(
        auth_db,
        "UPDATE users SET is_admin = true, password_hash = %s WHERE id = %s",
        (NO_PASSWORD_HASH, user.id),
    )


def test_cannot_deactivate_the_last_admin_who_has_a_password(
    auth_db: AccountsStore,
) -> None:
    # A provider outage would otherwise leave no admin able to sign in.
    owner = _bootstrap_admin(auth_db)
    sso_admin = _register_via_invite(auth_db, owner, "sso-admin")
    _make_password_less_admin(auth_db, sso_admin)

    with pytest.raises(ForbiddenError, match="password"):
        deactivate_account(sso_admin.id, owner.id, auth_db)

    row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (owner.id,)
    ).fetchone()
    assert row["is_active"] == 1


def test_can_deactivate_a_password_admin_when_another_has_one(
    auth_db: AccountsStore,
) -> None:
    owner = _bootstrap_admin(auth_db)
    second = _register_via_invite(auth_db, owner, "second")
    run(auth_db, "UPDATE users SET is_admin = true WHERE id = %s", (second.id,))

    deactivate_account(second.id, owner.id, auth_db)

    row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (owner.id,)
    ).fetchone()
    assert row["is_active"] == 0


def test_can_deactivate_a_password_less_admin(auth_db: AccountsStore) -> None:
    owner = _bootstrap_admin(auth_db)
    sso_admin = _register_via_invite(auth_db, owner, "sso-admin")
    _make_password_less_admin(auth_db, sso_admin)

    deactivate_account(owner.id, sso_admin.id, auth_db)

    row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (sso_admin.id,)
    ).fetchone()
    assert row["is_active"] == 0


def test_deactivate_nonexistent_account_is_a_noop(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)

    deactivate_account(admin.id, 999999, auth_db)

    row = run(
        auth_db, "SELECT is_active FROM users WHERE id = %s", (admin.id,)
    ).fetchone()
    assert row["is_active"] == 1


def test_list_accounts_returns_metadata_for_every_account_never_a_password_hash(
    auth_db: AccountsStore,
) -> None:
    admin = _bootstrap_admin(auth_db)
    target = _register_via_invite(auth_db, admin, "target")

    accounts = list_accounts(auth_db)

    assert {account.id for account in accounts} == {admin.id, target.id}
    by_id = {account.id: account for account in accounts}
    assert by_id[admin.id].username == "admin"
    assert by_id[admin.id].is_admin is True
    assert by_id[admin.id].is_active is True
    assert by_id[target.id].username == "target"
    assert by_id[target.id].is_admin is False
    assert by_id[target.id].is_active is True
    for account in accounts:
        assert not hasattr(account, "password_hash")


def test_list_accounts_reflects_deactivation(auth_db: AccountsStore) -> None:
    admin = _bootstrap_admin(auth_db)
    target = _register_via_invite(auth_db, admin, "target")

    deactivate_account(admin.id, target.id, auth_db)

    accounts = {account.id: account for account in list_accounts(auth_db)}
    assert accounts[target.id].is_active is False
    assert accounts[admin.id].is_active is True
