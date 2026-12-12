"""Where vaults created in the app live, and which names and folders are
free (KTD11, KTD16).

Runtime vaults are folders named after the vault inside one base folder,
`CEREBRUM_VAULTS_DIR`, and are recorded in the accounts database's
`vaults` table. This module holds the rules that keep every vault
on a folder of its own: the same `check_vault_folder` runs when a vault is
created, when it is restored and at startup, and `check_base_folder` keeps
the base folder away from every other vault, index and accounts database.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from cerebrum.auth_db import auth_write_lock
from cerebrum.notes.service import vault_folder_ids
from cerebrum.settings import _VAULT_NAME, _VAULT_NAME_RULE, Settings, VaultConfig

logger = logging.getLogger(__name__)

# Marker files a container runtime creates inside every container.
_CONTAINER_MARKERS = (Path("/.dockerenv"), Path("/run/.containerenv"))


class VaultRegistryError(ValueError):
    """A vault name or folder that can't be used; the message says why."""


@dataclass(frozen=True)
class VaultFootprint:
    """What another vault occupies on disk: its name, folder and index."""

    name: str
    root: Path
    index_path: Path


def footprints(configs: Iterable[VaultConfig]) -> list[VaultFootprint]:
    return [VaultFootprint(c.name, c.root, c.index_path) for c in configs]


def validate_vault_name(name: str) -> str:
    """The name when it fits the vault-name pattern, else a clear error."""
    if not _VAULT_NAME.match(name):
        raise VaultRegistryError(f"vault name {name!r} must be {_VAULT_NAME_RULE}")
    return name


def runtime_vault_names(auth_db: sqlite3.Connection) -> dict[str, bool]:
    """Every runtime vault name, mapped to whether it is removed."""
    with auth_write_lock:
        rows = auth_db.execute(
            "SELECT key, removed_at FROM vaults WHERE source = 'runtime'"
        ).fetchall()
    return {row[0]: row[1] is not None for row in rows}


def check_name_free(
    name: str, auth_db: sqlite3.Connection, configs: Iterable[VaultConfig]
) -> str:
    """Validate a new vault's name and refuse one already used by the main
    vault, an env vault or any runtime vault, removed ones included (a
    removed name stays taken until it is restored)."""
    validate_vault_name(name)
    for config in configs:
        if config.name == name:
            source = "the main vault" if config.is_default else "an extra vault"
            raise VaultRegistryError(f"vault name {name!r} is already used by {source}")
    runtime = runtime_vault_names(auth_db)
    if name in runtime:
        if runtime[name]:
            raise VaultRegistryError(
                f"vault name {name!r} belongs to a removed vault: restore it instead"
            )
        raise VaultRegistryError(f"vault name {name!r} is already used by a vault")
    return name


def _overlap(a: Path, b: Path) -> bool:
    """Whether two resolved paths are the same or one is inside the other."""
    return a.is_relative_to(b) or b.is_relative_to(a)


def _folder_id(path: Path) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino)


def _safe_folder_ids(root: Path) -> set[tuple[int, int]]:
    try:
        return vault_folder_ids(root) if root.is_dir() else set()
    except OSError:
        return set()


def check_vault_folder(
    base: Path,
    name: str,
    others: Iterable[VaultFootprint],
    auth_db_path: Path,
) -> Path:
    """KTD16: the resolved folder `<base>/<name>` for a runtime vault, or a
    `VaultRegistryError` naming what is wrong with it. `others` is every
    other vault (main, env and runtime); a vault's own entry, matched by
    name, is skipped."""
    folder = base / name
    if folder.is_symlink():
        raise VaultRegistryError(
            f"{folder} is a symbolic link; a vault's folder must be a real folder "
            "of its own"
        )
    resolved = folder.resolve()
    if resolved.parent != base.resolve():
        raise VaultRegistryError(
            f"{folder} resolves to {resolved}, which is not directly inside "
            f"the base folder {base}"
        )
    own_id = _folder_id(resolved)
    own_ids = _safe_folder_ids(resolved) if own_id else set()
    if _overlap(resolved, auth_db_path.resolve()):
        raise VaultRegistryError(
            f"{folder} holds or sits on the accounts database ({auth_db_path})"
        )
    for other in others:
        if other.name == name:
            continue
        root = other.root.resolve()
        if _overlap(resolved, root):
            raise VaultRegistryError(
                f"{folder} is, contains or sits inside vault {other.name!r} ({root})"
            )
        if _overlap(resolved, other.index_path.resolve()):
            raise VaultRegistryError(
                f"{folder} is, contains or sits inside the index of vault "
                f"{other.name!r} ({other.index_path})"
            )
        other_ids = _safe_folder_ids(root)
        root_id = _folder_id(root)
        if (own_id is not None and own_id in other_ids) or (
            root_id is not None and root_id in own_ids
        ):
            raise VaultRegistryError(
                f"{folder} is the same folder as vault {other.name!r} ({root}), "
                "or a folder inside it, on the host (a bind mount or link)"
            )
    return resolved


def check_base_folder(
    base: Path, configs: Iterable[VaultConfig], auth_db_path: Path
) -> None:
    """Refuse a base folder inside the main vault, or holding the main
    vault, the accounts database, an index or an env vault's folder,
    compared by resolved path and by `(st_dev, st_ino)`."""
    resolved = base.resolve()
    base_id = _folder_id(resolved)
    base_ids = _safe_folder_ids(resolved) if base_id else set()
    for config in configs:
        label = "the main vault" if config.is_default else f"vault {config.name!r}"
        root = config.root.resolve()
        if _overlap(resolved, root):
            raise VaultRegistryError(
                f"CEREBRUM_VAULTS_DIR ({base}) is, contains or sits inside {label} "
                f"({config.root}): use a folder of its own"
            )
        if config.index_path.resolve().is_relative_to(resolved):
            raise VaultRegistryError(
                f"CEREBRUM_VAULTS_DIR ({base}) holds the index of {label} "
                f"({config.index_path}): use a folder of its own"
            )
        root_id = _folder_id(root)
        if (base_id is not None and base_id in _safe_folder_ids(root)) or (
            root_id is not None and root_id in base_ids
        ):
            raise VaultRegistryError(
                f"CEREBRUM_VAULTS_DIR ({base}) is the same folder as {label} "
                f"({config.root}), or holds or sits inside it, on the host "
                "(a bind mount or link): use a folder of its own"
            )
    if auth_db_path.resolve().is_relative_to(resolved):
        raise VaultRegistryError(
            f"CEREBRUM_VAULTS_DIR ({base}) holds the accounts database "
            f"({auth_db_path}): use a folder of its own"
        )


def running_in_container() -> bool:
    return any(marker.exists() for marker in _CONTAINER_MARKERS)


def on_root_filesystem(path: Path) -> bool:
    """Whether `path`, or its nearest existing parent, is on the same
    filesystem as `/`: in a container, the container's own, which is gone
    with the container."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return os.stat(probe).st_dev == os.stat("/").st_dev
    except OSError:
        return False


def vaults_dir_not_mounted(base: Path) -> bool:
    """True when this runs in a container and `base` is on the container's
    own filesystem."""
    return running_in_container() and on_root_filesystem(base)


def check_vaults_dir_at_startup(settings: Settings) -> bool:
    """Validate `CEREBRUM_VAULTS_DIR` before any vault starts; raises
    `RuntimeError` for a bad folder. Returns whether the folder is not
    mounted (logging a warning), false when the setting is blank."""
    base = settings.cerebrum_vaults_dir
    if base is None:
        return False
    try:
        check_base_folder(base, settings.vault_configs(), settings.auth_db_path)
    except VaultRegistryError as exc:
        raise RuntimeError(str(exc)) from exc
    if vaults_dir_not_mounted(base):
        logger.warning(
            "CEREBRUM_VAULTS_DIR (%s) is on the container's own filesystem, so "
            "vaults created in the app are lost when the container is "
            "replaced: mount a host folder there",
            base,
        )
        return True
    return False


def refuse_names_of_runtime_vaults(
    auth_db: sqlite3.Connection, configs: Iterable[VaultConfig]
) -> None:
    """Stop startup when the main vault or an env vault has the name of a
    runtime vault (removed ones included), which would let two vaults
    share offline copies and MCP settings kept by name."""
    runtime = runtime_vault_names(auth_db)
    for config in configs:
        if config.name in runtime:
            source = (
                "the main vault (CEREBRUM_VAULT_NAME)"
                if config.is_default
                else "a vault in CEREBRUM_VAULTS"
            )
            state = "removed " if runtime[config.name] else ""
            raise RuntimeError(
                f"vault name {config.name!r}, set for {source}, is already the "
                f"name of a {state}runtime vault in the accounts database: "
                "rename it, or restore and keep the runtime vault"
            )
