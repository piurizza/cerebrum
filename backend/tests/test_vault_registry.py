"""The base folder for vaults created in the app, the `vaults`
table, and the name and folder rules (U9, KTD11, KTD16)."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum import vault_registry
from cerebrum.auth_db import AccountsStore
from cerebrum.auth_db import connect as connect_auth_db
from cerebrum.main import create_app
from cerebrum.settings import Settings, VaultConfig, get_settings
from cerebrum.vault_registry import (
    VaultFootprint,
    VaultRegistryError,
    check_base_folder,
    check_name_free,
    check_vault_folder,
    refuse_names_of_runtime_vaults,
    validate_vault_name,
)
from tests.accounts_sql import run
from tests.mcp_test_support import issue_test_access_token
from tests.test_vault_routes import vault_config


@pytest.fixture
def auth_db(tmp_path: Path) -> Iterator[AccountsStore]:
    conn = connect_auth_db(tmp_path / "state" / "auth.sqlite3")
    yield conn
    conn.close()


def _config(name: str, root: Path, *, is_default: bool = False) -> VaultConfig:
    return replace(
        vault_config(name, is_default=is_default),
        root=root,
        index_path=root / ".cerebrum" / "index.sqlite3",
    )


def _add_runtime(conn: AccountsStore, name: str, *, removed: bool) -> None:
    run(
        conn,
        "INSERT INTO vaults (key, source, created_at, removed_at) "
        "VALUES (?, 'runtime', '2026-01-01T00:00:00Z', ?)",
        (name, "2026-02-01T00:00:00Z" if removed else None),
    )


# Names.


@pytest.mark.parametrize("name", ["Sales", "a/b", "..", ""])
def test_bad_names_are_refused(name: str) -> None:
    with pytest.raises(VaultRegistryError, match="must be lowercase"):
        validate_vault_name(name)


def test_a_plain_name_is_accepted() -> None:
    assert validate_vault_name("alpha-1_b") == "alpha-1_b"


def test_taken_names_are_refused(tmp_path: Path, auth_db: AccountsStore) -> None:
    configs = [
        _config("shared", tmp_path / "main", is_default=True),
        _config("beta", tmp_path / "beta"),
    ]
    _add_runtime(auth_db, "live", removed=False)
    _add_runtime(auth_db, "gone", removed=True)

    with pytest.raises(VaultRegistryError, match="main vault"):
        check_name_free("shared", auth_db, configs)
    with pytest.raises(VaultRegistryError, match="extra vault"):
        check_name_free("beta", auth_db, configs)
    with pytest.raises(VaultRegistryError, match="already used"):
        check_name_free("live", auth_db, configs)
    with pytest.raises(VaultRegistryError, match="restore it instead"):
        check_name_free("gone", auth_db, configs)
    assert check_name_free("alpha", auth_db, configs) == "alpha"


# The folder check (KTD16).


def _others(tmp_path: Path) -> tuple[Path, list[VaultFootprint]]:
    main = tmp_path / "main"
    (main / "sub").mkdir(parents=True)
    base = tmp_path / "base"
    base.mkdir()
    return base, [VaultFootprint("shared", main, main / ".cerebrum" / "index.sqlite3")]


def test_a_free_folder_passes_and_may_not_exist_yet(tmp_path: Path) -> None:
    base, others = _others(tmp_path)
    auth = tmp_path / "state" / "auth.sqlite3"

    assert check_vault_folder(base, "alpha", others, auth) == (base / "alpha").resolve()
    (base / "alpha").mkdir()
    assert check_vault_folder(base, "alpha", others, auth) == (base / "alpha").resolve()


def test_a_symlink_to_another_vault_is_refused(tmp_path: Path) -> None:
    base, others = _others(tmp_path)
    (base / "alpha").symlink_to(others[0].root, target_is_directory=True)

    with pytest.raises(VaultRegistryError, match="symbolic link"):
        check_vault_folder(base, "alpha", others, tmp_path / "auth.sqlite3")


def test_a_folder_resolving_outside_the_base_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, others = _others(tmp_path)
    # A symlinked parent inside the name, which `is_symlink` does not see.
    real = tmp_path / "elsewhere"
    real.mkdir()
    link_base = tmp_path / "linked"
    link_base.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    (real / "alpha").symlink_to(others[0].root, target_is_directory=True)

    with pytest.raises(VaultRegistryError, match="not directly inside"):
        check_vault_folder(link_base, "alpha", others, tmp_path / "auth.sqlite3")


def test_a_folder_holding_or_inside_another_vault_is_refused(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    others = [VaultFootprint("shared", main, main / ".cerebrum" / "index.sqlite3")]

    # The base is the main vault's folder, so `<base>/sub` sits inside it.
    with pytest.raises(VaultRegistryError, match="inside vault 'shared'"):
        check_vault_folder(main, "sub", others, tmp_path / "auth.sqlite3")
    # The vault folder contains another vault's folder.
    base = tmp_path / "base"
    (base / "outer" / "inner").mkdir(parents=True)
    nested = [VaultFootprint("beta", base / "outer" / "inner", Path("/x/i.sqlite3"))]
    with pytest.raises(VaultRegistryError, match="vault 'beta'"):
        check_vault_folder(base, "outer", nested, tmp_path / "auth.sqlite3")


def test_a_folder_holding_an_index_or_the_accounts_database_is_refused(
    tmp_path: Path,
) -> None:
    base = tmp_path / "base"
    (base / "alpha").mkdir(parents=True)
    other = VaultFootprint("beta", tmp_path / "beta", base / "alpha" / "i.sqlite3")

    with pytest.raises(VaultRegistryError, match="index of vault 'beta'"):
        check_vault_folder(base, "alpha", [other], tmp_path / "auth.sqlite3")
    with pytest.raises(VaultRegistryError, match="accounts database"):
        check_vault_folder(base, "alpha", [], base / "alpha" / "auth.sqlite3")


def test_the_same_device_and_inode_as_a_folder_in_another_vault_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bind mount shows one host folder at two paths; paths can't tell,
    but `(st_dev, st_ino)` can. Simulated by giving `<base>/alpha` the id
    of a subfolder inside the main vault."""
    base, others = _others(tmp_path)
    (base / "alpha").mkdir()
    target = os.stat(others[0].root / "sub")
    real_stat = os.stat
    alpha = str((base / "alpha").resolve())

    def fake_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if str(path) == alpha:
            return target
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", fake_stat)

    with pytest.raises(VaultRegistryError, match="same folder as vault 'shared'"):
        check_vault_folder(base, "alpha", others, tmp_path / "auth.sqlite3")


def test_a_vaults_own_footprint_is_skipped(tmp_path: Path) -> None:
    base, _ = _others(tmp_path)
    (base / "alpha").mkdir()
    own = [
        VaultFootprint(
            "alpha", base / "alpha", base / "alpha" / ".cerebrum" / "index.sqlite3"
        )
    ]

    assert check_vault_folder(base, "alpha", own, tmp_path / "a.sqlite3")


# The base folder.


def test_base_folder_rules(tmp_path: Path) -> None:
    main = tmp_path / "main"
    (main / ".cerebrum").mkdir(parents=True)
    configs = [_config("shared", main, is_default=True)]
    auth = main / ".cerebrum" / "auth.sqlite3"

    check_base_folder(tmp_path / "base", configs, auth)
    with pytest.raises(VaultRegistryError, match="the main vault"):
        check_base_folder(main / "made", configs, auth)
    with pytest.raises(VaultRegistryError, match="the main vault"):
        check_base_folder(tmp_path, configs, auth)
    # Holds only the accounts database and an index, not a vault.
    elsewhere = _config("beta", tmp_path / "beta")
    state = tmp_path / "state"
    state.mkdir()
    with pytest.raises(VaultRegistryError, match="accounts database"):
        check_base_folder(state, [elsewhere], state / "auth.sqlite3")
    index_config = VaultConfig(
        **{
            **elsewhere.__dict__,
            "index_path": state / "i.sqlite3",
        }
    )
    with pytest.raises(VaultRegistryError, match="holds the index"):
        check_base_folder(state, [index_config], tmp_path / "auth.sqlite3")


def test_base_folder_same_device_and_inode_as_a_vault_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "main"
    (main / "sub").mkdir(parents=True)
    base = tmp_path / "base"
    base.mkdir()
    target = os.stat(main / "sub")
    real_stat = os.stat
    base_str = str(base.resolve())

    def fake_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if str(path) == base_str:
            return target
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", fake_stat)

    with pytest.raises(VaultRegistryError, match="same folder as the main vault"):
        check_base_folder(
            base, [_config("shared", main, is_default=True)], tmp_path / "a.sqlite3"
        )


# Names at startup.


def test_env_or_main_names_matching_a_runtime_row_are_refused(
    tmp_path: Path, auth_db: AccountsStore
) -> None:
    _add_runtime(auth_db, "gone", removed=True)
    _add_runtime(auth_db, "live", removed=False)

    refuse_names_of_runtime_vaults(
        auth_db, [_config("shared", tmp_path, is_default=True)]
    )
    with pytest.raises(
        RuntimeError, match="'gone'.*CEREBRUM_VAULT_NAME.*removed runtime"
    ):
        refuse_names_of_runtime_vaults(
            auth_db, [_config("gone", tmp_path, is_default=True)]
        )
    with pytest.raises(RuntimeError, match="'live'.*CEREBRUM_VAULTS.*runtime vault"):
        refuse_names_of_runtime_vaults(auth_db, [_config("live", tmp_path / "x")])


# Through the app's startup.


def _start(monkeypatch: pytest.MonkeyPatch, vault: Path, **env: str) -> TestClient:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(vault))
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    return TestClient(create_app())


def test_a_base_folder_inside_the_main_vault_fails_startup(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _start(monkeypatch, vault, CEREBRUM_VAULTS_DIR=str(vault / "made"))
    try:
        with pytest.raises(RuntimeError, match="inside the main vault"), client:
            pass
    finally:
        get_settings.cache_clear()


def test_a_base_folder_holding_the_accounts_database_fails_startup(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base"
    client = _start(
        monkeypatch,
        vault,
        CEREBRUM_VAULTS_DIR=str(base),
        CEREBRUM_AUTH_DB_PATH=str(base / "auth.sqlite3"),
    )
    try:
        with pytest.raises(RuntimeError, match="holds the accounts database"), client:
            pass
    finally:
        get_settings.cache_clear()


def test_a_blank_setting_turns_runtime_vaults_off(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _start(monkeypatch, vault)
    with client:
        token = issue_test_access_token(client)
        response = client.get(
            "/api/instance-settings", headers={"Authorization": f"Bearer {token}"}
        )
    get_settings.cache_clear()

    assert response.json()["vaults_dir"] == ""
    assert response.json()["vaults_dir_not_mounted"] is False


@pytest.mark.parametrize(
    ("container", "on_root", "expected"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_container_warning_and_flag(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    container: bool,
    on_root: bool,
    expected: bool,
) -> None:
    monkeypatch.setattr(vault_registry, "running_in_container", lambda: container)
    monkeypatch.setattr(vault_registry, "on_root_filesystem", lambda _path: on_root)
    base = tmp_path / "base"
    client = _start(monkeypatch, vault, CEREBRUM_VAULTS_DIR=str(base))
    with caplog.at_level(logging.WARNING, logger="cerebrum.vault_registry"), client:
        token = issue_test_access_token(client)
        body = client.get(
            "/api/instance-settings", headers={"Authorization": f"Bearer {token}"}
        ).json()
    get_settings.cache_clear()

    assert body["vaults_dir"] == str(base)
    assert body["vaults_dir_not_mounted"] is expected
    warned = any("container's own filesystem" in r.message for r in caplog.records)
    assert warned is expected


def test_the_real_detection_helpers(tmp_path: Path) -> None:
    assert isinstance(vault_registry.running_in_container(), bool)
    # A folder that does not exist yet is judged by its nearest parent.
    assert isinstance(vault_registry.on_root_filesystem(tmp_path / "a" / "b"), bool)


def test_a_removed_runtime_name_used_by_the_main_vault_fails_startup(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _start(monkeypatch, vault)
    with first:
        pass
    conn = connect_auth_db(get_settings().auth_db_path)
    _add_runtime(conn, "gone", removed=True)
    conn.close()

    client = _start(monkeypatch, vault, CEREBRUM_VAULT_NAME="gone")
    try:
        with pytest.raises(RuntimeError, match="'gone'.*CEREBRUM_VAULT_NAME"), client:
            pass
    finally:
        get_settings.cache_clear()


def test_a_removed_runtime_name_used_by_an_env_vault_fails_startup(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _start(monkeypatch, vault)
    with first:
        pass
    conn = connect_auth_db(get_settings().auth_db_path)
    _add_runtime(conn, "gone", removed=True)
    conn.close()
    extra = tmp_path / "extra"
    extra.mkdir()

    client = _start(
        monkeypatch,
        vault,
        CEREBRUM_VAULTS=f'[{{"name": "gone", "path": "{extra}"}}]',
    )
    try:
        with pytest.raises(RuntimeError, match="'gone'.*CEREBRUM_VAULTS"), client:
            pass
    finally:
        get_settings.cache_clear()


def test_vaults_dir_defaults_to_off_and_blank_means_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CEREBRUM_VAULTS_DIR", raising=False)
    assert Settings().cerebrum_vaults_dir is None
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", "  ")
    assert Settings().cerebrum_vaults_dir is None
    monkeypatch.setenv("CEREBRUM_VAULTS_DIR", " /data/made ")
    assert Settings().cerebrum_vaults_dir == Path("/data/made")
