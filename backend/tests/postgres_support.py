"""A real PostgreSQL for the tests: `CEREBRUM_TEST_DATABASE_URL` names one that
may be written to, by a user that may create databases."""

from __future__ import annotations

import atexit
import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from cerebrum.auth_db import AccountsStore
from cerebrum.database.migrate import migrate
from cerebrum.database.pool import Pool, open_pool
from cerebrum.history import recorder


def server_url() -> str:
    url = os.environ.get("CEREBRUM_TEST_DATABASE_URL", "")
    if not url:
        pytest.fail(
            "The tests need a PostgreSQL server in CEREBRUM_TEST_DATABASE_URL: see"
            " website/docs/development/testing.md"
        )
    return url


def _url(name: str) -> str:
    return make_conninfo("", **{**conninfo_to_dict(server_url()), "dbname": name})


def _new_name() -> str:
    return f"cerebrum_test_{secrets.token_hex(6)}"


def _create(name: str, options: str = "") -> None:
    with psycopg.connect(server_url(), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}" {options}'.encode())


def _drop(name: str) -> None:
    with psycopg.connect(server_url(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)'.encode())


@contextmanager
def new_database(options: str = "") -> Iterator[str]:
    """An empty database."""
    name = _new_name()
    _create(name, options)
    try:
        yield _url(name)
    finally:
        _drop(name)


@cache
def _with_tables() -> str:
    """A database with the tables in it, to copy for each test: faster than
    making them again."""
    name = _new_name()
    _create(name)
    atexit.register(_drop, name)
    with open_pool(_url(name)) as pool:
        migrate(pool)
    return name


class TestDatabases:
    """The databases of one test. One is made when it is first opened, as most
    tests need none."""

    __test__ = False

    def __init__(self) -> None:
        self.main = _url(_new_name())
        self._made: list[str] = []
        self._pools: list[Pool] = []

    def another(self) -> str:
        """The address of a second one, for another server."""
        return _url(_new_name())

    def open_pool(self, url: str, *, processes: int = 1) -> Pool:
        """`database.pool.open_pool`, with a database behind it."""
        name = str(conninfo_to_dict(url)["dbname"])
        if name.startswith("cerebrum_test_") and name not in self._made:
            _create(name, f'TEMPLATE "{_with_tables()}"')
            self._made.append(name)
            with psycopg.connect(url) as conn:
                # As if its tables were made just now.
                conn.execute(
                    "UPDATE instance SET audience = 'cerebrum:' || gen_random_uuid()"
                )
        pool = open_pool(url, processes=processes)
        self._pools.append(pool)
        return pool

    def drop(self) -> None:
        for pool in self._pools:
            pool.close()
        for name in self._made:
            _drop(name)


_current: list[TestDatabases] = []


@contextmanager
def databases_of_a_test() -> Iterator[TestDatabases]:
    databases = TestDatabases()
    _current.append(databases)
    try:
        yield databases
    finally:
        _current.pop()
        databases.drop()


def connect_accounts(*, another: bool = False) -> AccountsStore:
    """The accounts of the running test's servers, or new ones of `another`."""
    databases = _current[-1]
    url = databases.another() if another else databases.main
    return AccountsStore(databases.open_pool(url))


def connect_pool() -> Pool:
    """Connections to the database of the running test's servers."""
    databases = _current[-1]
    return databases.open_pool(databases.main)


def attach_history(
    vault: Path, name: str = "@main", old_file: Path | None = None
) -> None:
    recorder.attach(vault, name, connect_pool(), old_file)
