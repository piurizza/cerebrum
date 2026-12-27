from pathlib import Path

import pytest

from cerebrum.auth_db import AccountsStore, connect
from tests.accounts_sql import run

_ADD = "INSERT INTO startup_backfills (name, done_at) VALUES (?, '2026-01-01')"


@pytest.fixture
def store(tmp_path: Path) -> AccountsStore:
    return connect(tmp_path / "auth.sqlite3")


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
        store.after_commit(lambda: saved.append(not conn.in_transaction))
        assert not saved

    assert saved == [True]


@pytest.mark.parametrize("fails", [False, True])
def test_reading_refuses_and_undoes_a_write(store: AccountsStore, fails: bool) -> None:
    error = ValueError if fails else RuntimeError
    with pytest.raises(error), store.reading() as conn:
        conn.execute(_ADD, ("a",))
        if fails:
            raise ValueError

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
