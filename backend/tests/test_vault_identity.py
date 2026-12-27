"""A vault's identity (KTD21): rules and policy hang off a stable id, so a
name that comes to mean a different folder never inherits them, while a
vault that is only moved, or taken out of the settings and put back, keeps
them."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cerebrum.accounts.vault_access import MAIN_VAULT_KEY, rule_key, vault_role
from cerebrum.accounts.vault_identity import reconcile_vaults
from cerebrum.accounts.vault_policy import VaultPolicy, get_vault_policy
from cerebrum.accounts.vault_rules import list_vault_rules, list_vault_rules_on
from cerebrum.auth_db import AccountsStore
from cerebrum.main import create_app
from cerebrum.settings import VaultConfig, get_settings
from tests.accounts_sql import run
from tests.test_vault_routes import vault_config
from tests.vault_rows import add_rule, rules_on, set_default

_MEMBER = 2


@pytest.fixture
def accounts(auth_db: AccountsStore) -> AccountsStore:
    with auth_db.writing() as conn:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, created_at)"
            " VALUES (%s, 'member', 'x', '2026-01-01T00:00:00')",
            (_MEMBER,),
        )
    return auth_db


def _main(root: str = "/vaults/main", name: str = "default") -> VaultConfig:
    return replace(vault_config(name, is_default=True), root=Path(root))


def _env(name: str, root: str) -> VaultConfig:
    return replace(vault_config(name), root=Path(root))


def _row(db: AccountsStore, key: str) -> sqlite3.Row:
    """The row that is not removed under `key`."""
    row = run(
        db, "SELECT * FROM vaults WHERE key = %s AND removed_at IS NULL", (key,)
    ).fetchone()
    assert row is not None, key
    return row  # type: ignore[no-any-return]


def _rows(db: AccountsStore, key: str) -> list[sqlite3.Row]:
    return run(db, "SELECT * FROM vaults WHERE key = %s ORDER BY id", (key,)).fetchall()


def test_every_configured_vault_gets_a_row_with_its_folder(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])

    main, hr = _row(accounts, MAIN_VAULT_KEY), _row(accounts, "hr")
    assert (main["source"], main["last_root"]) == ("main", "/vaults/main")
    assert (hr["source"], hr["last_root"]) == ("env", "/vaults/hr")
    assert main["last_seen_at"] and hr["last_seen_at"]
    assert (main["absent_since"], hr["absent_since"]) == (None, None)
    assert main["removed_at"] is None and main["created_by"] is None


def test_reconciling_again_keeps_every_id_and_every_rule(
    accounts: AccountsStore,
) -> None:
    configs = [_main(), _env("hr", "/vaults/hr")]
    reconcile_vaults(accounts, configs)
    add_rule(accounts, _MEMBER, "hr", "write")
    ids = {key: _row(accounts, key)["id"] for key in (MAIN_VAULT_KEY, "hr")}

    reconcile_vaults(accounts, configs)

    assert {key: _row(accounts, key)["id"] for key in ids} == ids
    assert rules_on(accounts, "hr") == [(_MEMBER, "write")]


def test_the_main_vault_keeps_its_rules_when_it_moves_or_is_renamed(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main()])
    add_rule(accounts, _MEMBER, MAIN_VAULT_KEY, "none")
    main_id = _row(accounts, MAIN_VAULT_KEY)["id"]

    # It was configured at every startup, so a new folder and a new name are
    # the same vault, found again.
    moved = _main("/elsewhere/notes", name="personal")
    reconcile_vaults(accounts, [moved])

    row = _row(accounts, MAIN_VAULT_KEY)
    assert row["id"] == main_id
    assert row["last_root"] == "/elsewhere/notes"
    assert vault_role(accounts, str(_MEMBER), moved) is None
    assert len(_rows(accounts, MAIN_VAULT_KEY)) == 1


def test_an_env_vault_that_moves_while_present_keeps_its_rules(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    add_rule(accounts, _MEMBER, "hr", "read")

    reconcile_vaults(accounts, [_main(), _env("hr", "/mnt/new-disk/hr")])

    assert rules_on(accounts, "hr") == [(_MEMBER, "read")]
    assert _row(accounts, "hr")["last_root"] == "/mnt/new-disk/hr"


def test_an_env_vault_taken_out_is_kept_and_marked_absent(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    add_rule(accounts, _MEMBER, "hr", "read")
    seen = _row(accounts, "hr")["last_seen_at"]

    reconcile_vaults(accounts, [_main()])
    first_absent = _row(accounts, "hr")["absent_since"]
    reconcile_vaults(accounts, [_main()])

    row = _row(accounts, "hr")
    assert first_absent is not None
    # Stamped once, at the first startup that did not list it, and its last
    # sighting left as it was.
    assert row["absent_since"] == first_absent
    assert row["last_seen_at"] == seen
    assert row["removed_at"] is None
    assert rules_on(accounts, "hr") == [(_MEMBER, "read")]
    # Its rules stay visible to an admin, to remove them.
    assert [(r.vault, r.role) for r in list_vault_rules(accounts, "default")] == [
        ("hr", "read")
    ]


def test_an_env_vault_listed_again_at_the_same_folder_gets_its_rules_back(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    add_rule(accounts, _MEMBER, "hr", "read")
    set_default(accounts, "hr", "write")
    hr_id = _row(accounts, "hr")["id"]
    reconcile_vaults(accounts, [_main()])

    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])

    row = _row(accounts, "hr")
    assert (row["id"], row["absent_since"]) == (hr_id, None)
    assert rules_on(accounts, "hr") == [(_MEMBER, "read")]
    assert get_vault_policy(accounts, "hr") == VaultPolicy(access_without_rule="write")


def test_a_name_reused_for_another_folder_after_an_absence_starts_clean(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    add_rule(accounts, _MEMBER, "hr", "write")
    set_default(accounts, "hr", "write")
    old = _row(accounts, "hr")
    reconcile_vaults(accounts, [_main()])

    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/other-hr")])

    new = _row(accounts, "hr")
    assert new["id"] != old["id"]
    assert (new["source"], new["last_root"]) == ("env", "/vaults/other-hr")
    retired = run(
        accounts, "SELECT removed_at FROM vaults WHERE id = %s", (old["id"],)
    ).fetchone()
    assert retired["removed_at"] is not None
    # Nothing set for the old vault reaches the new one.
    assert rules_on(accounts, "hr") == []
    assert get_vault_policy(accounts, "hr") == VaultPolicy()
    assert list_vault_rules_on(accounts, "hr", "hr") == []
    assert list_vault_rules(accounts, "default") == []
    hr = _env("hr", "/vaults/other-hr")
    assert vault_role(accounts, str(_MEMBER), hr) is None
    assert len(_rows(accounts, "hr")) == 2


def test_a_name_reused_for_another_folder_stays_new_through_later_starts(
    accounts: AccountsStore,
) -> None:
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    reconcile_vaults(accounts, [_main()])
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/other-hr")])
    add_rule(accounts, _MEMBER, "hr", "read")
    new_id = _row(accounts, "hr")["id"]

    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/other-hr")])

    assert _row(accounts, "hr")["id"] == new_id
    assert rules_on(accounts, "hr") == [(_MEMBER, "read")]
    assert len(_rows(accounts, "hr")) == 2


def test_a_row_that_never_knew_its_folder_is_kept_when_it_comes_back_elsewhere(
    accounts: AccountsStore,
) -> None:
    """A database upgraded from 0.7.x has main and env rows with no folder
    until a first start: nothing says the vault changed."""
    with accounts.writing() as conn:
        conn.execute(
            "INSERT INTO vaults (key, source, created_at)"
            " VALUES ('hr', 'env', '2026-01-01T00:00:00')"
        )
    add_rule(accounts, _MEMBER, "hr", "read")
    reconcile_vaults(accounts, [_main()])
    assert _row(accounts, "hr")["absent_since"] is not None

    reconcile_vaults(accounts, [_main(), _env("hr", "/anywhere")])

    assert rules_on(accounts, "hr") == [(_MEMBER, "read")]
    assert _row(accounts, "hr")["last_root"] == "/anywhere"


def test_an_extra_vault_named_like_the_renamed_main_vault_is_retired(
    accounts: AccountsStore,
) -> None:
    """The name `hr` now belongs to the main vault, so an extra vault that
    had it before cannot keep its rules under it."""
    reconcile_vaults(accounts, [_main(), _env("hr", "/vaults/hr")])
    add_rule(accounts, _MEMBER, "hr", "none")
    add_rule(accounts, _MEMBER, MAIN_VAULT_KEY, "read")

    reconcile_vaults(accounts, [_main(name="hr")])

    assert [r.model_dump() for r in list_vault_rules(accounts, "hr")] == [
        {"user_id": _MEMBER, "vault": "hr", "role": "read"}
    ]
    assert rule_key(_main(name="hr")) == MAIN_VAULT_KEY


# Through the server's startup.


def _start(
    monkeypatch: pytest.MonkeyPatch, main: Path, extras: list[dict[str, str]]
) -> TestClient:
    monkeypatch.setenv("CEREBRUM_VAULT_PATH", str(main))
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    monkeypatch.setenv("WATCHER_ENABLED", "false")
    monkeypatch.setenv("CEREBRUM_VAULTS", json.dumps(extras) if extras else "")
    get_settings.cache_clear()
    return TestClient(create_app())


def _restart(
    monkeypatch: pytest.MonkeyPatch,
    main: Path,
    extras: list[dict[str, str]],
    check: str,
) -> list[tuple[int, str]]:
    """Start the server over `main` and `extras`, and return the rules the
    vault `check` has; `_MEMBER` has an account from the first start."""
    with _start(monkeypatch, main, extras) as client:
        db: AccountsStore = client.app.state.auth_db
        with db.writing() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, created_at)"
                " VALUES (%s, 'member', 'x', '2026-01-01T00:00:00')"
                " ON CONFLICT DO NOTHING",
                (_MEMBER,),
            )
        return rules_on(db, check)


def test_a_name_listed_again_for_another_folder_inherits_nothing_at_startup(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hr_a, hr_b = tmp_path / "hr-a", tmp_path / "hr-b"
    hr_a.mkdir()
    hr_b.mkdir()

    with _start(monkeypatch, vault, [{"name": "hr", "path": str(hr_a)}]) as client:
        db: AccountsStore = client.app.state.auth_db
        with db.writing() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, created_at)"
                " VALUES (%s, 'member', 'x', '2026-01-01T00:00:00')",
                (_MEMBER,),
            )
        add_rule(db, _MEMBER, "hr", "write")
        set_default(db, "hr", "read")
        add_rule(db, _MEMBER, MAIN_VAULT_KEY, "none")

    # A start without it only records that it was gone.
    assert _restart(monkeypatch, vault, [], "hr") == [(_MEMBER, "write")]
    # The same folder back: its rules too.
    assert _restart(monkeypatch, vault, [{"name": "hr", "path": str(hr_a)}], "hr") == [
        (_MEMBER, "write")
    ]
    assert _restart(monkeypatch, vault, [], "hr") == [(_MEMBER, "write")]

    # Another folder under the old name is another vault.
    assert _restart(monkeypatch, vault, [{"name": "hr", "path": str(hr_b)}], "hr") == []
    with _start(monkeypatch, vault, [{"name": "hr", "path": str(hr_b)}]) as client:
        db = client.app.state.auth_db
        assert get_vault_policy(db, "hr") == VaultPolicy()
        # The main vault was never away, so its rule is still there.
        assert rules_on(db, MAIN_VAULT_KEY) == [(_MEMBER, "none")]
    get_settings.cache_clear()
