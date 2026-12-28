import psycopg
import pytest
from psycopg.pq import TransactionStatus

from cerebrum.auth_db import AccountsStore
from tests.accounts_sql import run

_ADD = "INSERT INTO startup_backfills (name, done_at) VALUES (%s, '2026-01-01')"


@pytest.fixture(name="store")
def store_fixture(auth_db: AccountsStore) -> AccountsStore:
    return auth_db


def _names(store: AccountsStore) -> list[str]:
    return [row["name"] for row in run(store, "SELECT name FROM startup_backfills")]


def test_a_block_that_raises_wrote_nothing(store: AccountsStore) -> None:
    done: list[str] = []
    with pytest.raises(ValueError, match="no"), store.writing() as conn:
        conn.execute(_ADD, ("a",))
        store.after_commit(lambda: done.append("a"))
        raise ValueError("no")

    assert not _names(store)
    # What it asked for afterwards is not done by the next block either.
    with store.writing() as conn:
        conn.execute(_ADD, ("b",))
    assert _names(store) == ["b"]
    assert not done


def test_after_commit_runs_once_the_block_is_saved(store: AccountsStore) -> None:
    saved: list[bool] = []
    with store.writing() as conn:
        conn.execute(_ADD, ("a",))
        store.after_commit(
            lambda: saved.append(conn.info.transaction_status == TransactionStatus.IDLE)
        )
        assert not saved

    assert saved == [True]


def test_reading_refuses_a_write(store: AccountsStore) -> None:
    refused = psycopg.errors.ReadOnlySqlTransaction
    with pytest.raises(refused), store.reading() as conn:
        conn.execute(_ADD, ("a",))

    assert not _names(store)


def test_a_block_inside_another_is_an_error_not_a_wait_for_ever(
    store: AccountsStore,
) -> None:
    with (
        pytest.raises(RuntimeError, match="already in a block"),
        store.reading(),
        store.writing(),
    ):
        pass

    assert not _names(store)
