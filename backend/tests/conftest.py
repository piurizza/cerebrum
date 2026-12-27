from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.auth_db import AccountsStore
from cerebrum.index.index_file import IndexFile

# `cerebrum.main` builds a module-level `app = create_app()` at import time
# (so uvicorn can resolve the "cerebrum.main:app" string target) -- so the
# `from cerebrum.main import create_app` below already runs settings
# validation before any fixture, or even pytest's collection, gets a
# chance to run. setdefault (a real, process-wide env var, not the
# per-test `monkeypatch.setenv` the `client` fixture below uses) exists
# purely to satisfy that early construction; individual tests still
# override/unset these via monkeypatch as needed, which shadows this
# default for the duration of the test and restores it after.
os.environ.setdefault("AUTH_JWT_SECRET", "x" * 32)
os.environ.setdefault("AUTH_SETUP_TOKEN", "y" * 32)
# That same early construction must not see a provider half-configured in
# the shell or backend/.env either: every OIDC variable is pinned to its "no
# provider" value (blank outranks backend/.env) before `cerebrum.main` is
# imported. `_state_paths_inside_test_vault` re-pins them per test, and
# `fake_provider` turns the provider on.
# pylint: disable=wrong-import-position,ungrouped-imports
from tests.oidc_fake import OIDC_ENV_KEYS  # noqa: E402

for _oidc_key in OIDC_ENV_KEYS:
    os.environ[_oidc_key] = ""
os.environ["OIDC_ALLOW_INSECURE_ISSUER"] = "false"
os.environ["AUTH_PASSWORD_LOGIN"] = "true"

from cerebrum import backup, main  # noqa: E402
from cerebrum.accounts import throttle  # noqa: E402
from cerebrum.accounts.oidc import use_transport  # noqa: E402
from cerebrum.auth import Caller  # noqa: E402
from cerebrum.history import recorder  # noqa: E402
from cerebrum.history.versions import VaultHistory  # noqa: E402
from cerebrum.index.db import connect  # noqa: E402
from cerebrum.index.indexer import PendingRenameCache  # noqa: E402
from cerebrum.main import create_app  # noqa: E402
from cerebrum.settings import get_settings  # noqa: E402
from tests.mcp_test_support import (  # noqa: E402
    issue_test_access_token,
    wait_for_indexing,
)
from tests.oidc_fake import (  # noqa: E402
    FakeProvider,
    configure_oidc_env,
    pin_oidc_env_off,
)
from tests.postgres_support import (  # noqa: E402
    TestDatabases,
    attach_history,
    connect_accounts,
    databases_of_a_test,
    new_database,
)
from tests.settings_support import APP_EDITABLE_VARIABLES  # noqa: E402

# pylint: enable=wrong-import-position,ungrouped-imports


@pytest.fixture(autouse=True)
def _no_wrong_passwords_yet() -> None:
    throttle.forget_all()


@pytest.fixture(autouse=True)
def databases(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestDatabases]:
    """Every server a test starts uses a database of the test's own."""
    with databases_of_a_test() as own:
        monkeypatch.setenv("CEREBRUM_DATABASE_URL", own.main)
        for module in (main, backup):
            monkeypatch.setattr(module, "open_pool", own.open_pool)
        yield own


@pytest.fixture(autouse=True)
def _state_paths_inside_test_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the index and accounts database to their in-vault defaults for
    every test. A blank variable outranks backend/.env, so a developer's
    CEREBRUM_AUTH_DB_PATH (or one in the shell) can never point the suite at
    a real accounts database. Tests that need other paths set them again.
    Read-only mode and the OpenID Connect provider are pinned off, and the
    vaults to just the main one named `default`, with `write` for every
    account, no folder for vaults created in the app and no embeddings
    endpoint, for the same reason. The settings an admin can also edit in
    the app (`settings_store.py`) are pinned blank, which counts as not set
    on the server: their defaults apply and nothing is locked.
    `read_only_env` and `fake_provider` turn them back on."""
    monkeypatch.setenv("CEREBRUM_INDEX_PATH", "")
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", "")
    monkeypatch.setenv("CEREBRUM_VAULT_READ_ONLY", "false")
    monkeypatch.setenv("CEREBRUM_VAULTS", "")
    monkeypatch.setenv("CEREBRUM_VAULT_NAME", "")
    monkeypatch.setenv("CEREBRUM_MAIN_VAULT_ACCESS", "")
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", "")
    for name in APP_EDITABLE_VARIABLES:
        monkeypatch.setenv(name, "")
    # Search by meaning stays off, so no test reaches an embeddings endpoint
    # a developer's shell or backend/.env names.
    monkeypatch.setenv("CEREBRUM_EMBEDDINGS_URL", "")
    monkeypatch.setenv("CEREBRUM_MCP_SEARCH_BY_MEANING", "true")
    pin_oidc_env_off(monkeypatch)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    return vault_dir


@pytest.fixture
def db(vault: Path) -> Iterator[IndexFile]:
    conn = connect(vault / ".cerebrum" / "index.sqlite3")
    yield conn
    conn.close()


@pytest.fixture
def pending_renames() -> PendingRenameCache:
    """A fresh, isolated cross-window rename cache per test -- mirrors
    the `vault`/`db` fixture pattern rather than a module-level global,
    so tests never leak pending state into one another."""
    return PendingRenameCache(window_seconds=30)


@pytest.fixture
def auth_db() -> AccountsStore:
    return connect_accounts()


@pytest.fixture
def database_url() -> Iterator[str]:
    """An empty PostgreSQL database of this test's own."""
    with new_database() as url:
        yield url


@pytest.fixture
def mcp_caller(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Sign in-memory MCP tool calls in. A call through `fastmcp.Client(mcp)`
    carries no bearer token, so `resolve_vault` would refuse it; this
    stands in for the token's caller, a full session unless `read_only`
    says it is a read-only token. Callers start as account `1` (the plain
    member `mcp_test_support.member_accounts_db` holds); the returned
    function switches to another account id, or to `None` for no token
    at all."""
    signed_in: dict[str, Caller | None] = {"caller": Caller(user_id="1")}
    monkeypatch.setattr(
        "cerebrum.mcp.context.current_caller", lambda: signed_in["caller"]
    )

    def sign_in_as(user_id: str | None, *, read_only: bool = False) -> None:
        signed_in["caller"] = (
            None if user_id is None else Caller(user_id=user_id, read_only=read_only)
        )

    return sign_in_as


@pytest.fixture
def client(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    # auth_jwt_secret/auth_setup_token are required settings (see
    # settings.py) with no default -- app construction fails without them.
    # 32 "x"s / "y"s clear settings.py's minimum-length bar with room to
    # spare; the two differ so a test that leaks one into the other is
    # obvious rather than silently passing.
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        # Startup indexes in the background (KTD9); tests expect the index
        # to reflect the vault from the start (KTD12).
        wait_for_indexing(test_client)
        yield test_client
    get_settings.cache_clear()


@pytest.fixture
def read_only_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Turn on read-only vault mode, with the index and accounts database
    under `tmp_path/state/` -- read-only mode refuses to start with either
    inside the vault. Yields that state folder."""
    state_dir = tmp_path / "state"
    monkeypatch.setenv("CEREBRUM_VAULT_READ_ONLY", "true")
    monkeypatch.setenv("CEREBRUM_INDEX_PATH", str(state_dir / "index.sqlite3"))
    monkeypatch.setenv("CEREBRUM_AUTH_DB_PATH", str(state_dir / "auth.sqlite3"))
    get_settings.cache_clear()
    yield state_dir
    get_settings.cache_clear()


@pytest.fixture
def read_only_client(read_only_env: Path, client: TestClient) -> TestClient:
    """`client` on a read-only vault. `read_only_env` is listed first so
    its variables are set before `client` builds the app."""
    del read_only_env
    return client


@pytest.fixture
def authenticated_read_only_client(read_only_client: TestClient) -> TestClient:
    """`authenticated_client` on a read-only vault: signing in writes only
    the accounts database, which lives outside the vault."""
    token = issue_test_access_token(read_only_client)
    read_only_client.headers.update({"Authorization": f"Bearer {token}"})
    return read_only_client


@pytest.fixture
def authenticated_client(client: TestClient) -> TestClient:
    """Same `client` fixture, but with a real, live access token attached
    as a default `Authorization: Bearer <token>` header -- for REST tests
    that exercise routes now protected by `api_router`'s default auth
    dependency (U5) rather than the auth mechanism itself (see
    `test_rest_auth.py` for the latter).

    Bootstraps the one account this fixture needs via a real
    register-then-login round trip against this same `client`, reusing
    `mcp_test_support.issue_test_access_token()` (already written for the
    equivalent MCP-test need) rather than duplicating that dance here.
    `client`'s `AUTH_SETUP_TOKEN` env var (set by the `client` fixture
    above) is what lets that registration call succeed against an
    otherwise-empty `auth.sqlite3`.

    Setting the header on `client.headers` (an `httpx2.Client` default,
    applied to every request `client` makes from here on) rather than
    threading `headers=...` through every call site is what lets the three
    REST test files below switch fixtures with a mechanical rename instead
    of rewriting every request.
    """
    token = issue_test_access_token(client)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


@pytest.fixture
def fake_provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProvider]:
    """A fresh in-process OpenID Connect provider (`tests/oidc_fake.py`):
    the OIDC settings point at it, and every request `accounts/oidc.py`
    makes is routed to it instead of the network. Request it before
    `client` so the app is built with the provider configured."""
    configure_oidc_env(monkeypatch)
    provider = FakeProvider()
    use_transport(provider.transport)
    yield provider
    use_transport(None)
    get_settings.cache_clear()


@pytest.fixture
def history(vault: Path) -> Iterator[VaultHistory]:
    attach_history(vault)
    found = recorder.history_of(vault)
    assert found is not None
    yield found
    recorder.detach(vault)
