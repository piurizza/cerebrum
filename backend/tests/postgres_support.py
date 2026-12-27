"""A real PostgreSQL for the tests: `CEREBRUM_TEST_DATABASE_URL` names one that
may be written to, by a user that may create databases. Each test gets a
database of its own. Without it those tests skip, except where
`CEREBRUM_REQUIRE_POSTGRES=1` says they must run, as in CI."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def server_url() -> str:
    url = os.environ.get("CEREBRUM_TEST_DATABASE_URL", "")
    if not url and os.environ.get("CEREBRUM_REQUIRE_POSTGRES") == "1":
        pytest.fail(
            "CEREBRUM_REQUIRE_POSTGRES=1, but CEREBRUM_TEST_DATABASE_URL is empty"
        )
    if not url:
        pytest.skip("needs CEREBRUM_TEST_DATABASE_URL")
    return url


def new_database(options: str = "") -> Iterator[str]:
    server = server_url()
    name = f"cerebrum_test_{secrets.token_hex(6)}"
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}" {options}'.encode())
    try:
        yield make_conninfo("", **{**conninfo_to_dict(server), "dbname": name})
    finally:
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)'.encode())
