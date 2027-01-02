"""Starts the server: `python -m cerebrum.serve`, with several processes when
`CEREBRUM_PROCESSES` says so (`duties.py`, `following.py`)."""

from __future__ import annotations

import argparse
import logging
import math
import os
import re
import sys
from pathlib import Path

import uvicorn
from uvicorn.config import STARTUP_FAILURE
from uvicorn.supervisors import Multiprocess

from cerebrum.notes import file_lock
from cerebrum.settings import Settings, get_settings

# Seconds. Longer than nginx keeps an idle connection (frontend/docker-entrypoint.sh),
# which could otherwise send a request into one that is just being closed.
_KEEP_IDLE = 30

logger = logging.getLogger(__name__)

# What the container may use, as the system says it inside.
_LIMITS = Path("/sys/fs/cgroup")
_MOUNTS = Path("/proc/self/mountinfo")
# Kinds of disk on which processes see each other's writes to an index at once.
# Others may not say so, and the index gets damaged: folders that Docker Desktop shares
# with a container ("fakeowner"), other virtual machines' ("virtiofs", "9p"), network
# folders, and whatever is made with FUSE.
_FOR_SEVERAL = frozenset(
    ("ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "bcachefs", "jfs")
    + ("nilfs2", "overlay", "aufs", "tmpfs")
)


def processes(settings: Settings) -> int:
    """How many to start: one where they couldn't keep out of each other's way."""
    wanted = settings.cerebrum_processes or _fitting()
    if wanted == 1:
        return 1
    can_share = file_lock.share(settings.auth_db_path.with_name("notes.lock"))
    file_lock.unshare()
    if not can_share:
        logger.warning("one process answers all requests: this needs Linux")
        return 1
    disks = _disks()
    folders = [config.index_path.parent for config in settings.vault_configs()]
    if settings.cerebrum_vaults_dir is not None:
        base = settings.cerebrum_vaults_dir.resolve()
        # A vault in it can be a mount of its own.
        folders += [base, *(point for point, _ in disks if point.is_relative_to(base))]
    for folder in (*folders, settings.auth_db_path.parent):
        kind = _kind_of_disk(folder, disks)
        if kind is not None and kind not in _FOR_SEVERAL:
            logger.warning(
                "one process answers all requests: %s is on a disk of the kind %s, such"
                " as a shared or network folder, where several could damage the search"
                " index. For more, keep the index on another disk of this machine or in"
                " a Docker volume",
                folder,
                kind,
            )
            return 1
    return wanted


def _disks() -> list[tuple[Path, str]]:
    """Where each is mounted, and its kind. Empty when the system doesn't say."""
    try:
        lines = _MOUNTS.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    disks = []
    for line in lines:
        mount, _, disk = line.partition(" - ")
        # A space in a name is written as `\040`.
        name = re.sub(
            r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), mount.split()[4]
        )
        disks.append((Path(name), disk.split()[0]))
    return disks


def _kind_of_disk(folder: Path, disks: list[tuple[Path, str]]) -> str | None:
    """`folder` may not be there yet."""
    folder = folder.resolve()
    found, depth = None, 0
    for point, kind in disks:
        # The last one of the same place lies on top.
        if folder.is_relative_to(point) and len(point.parts) >= depth:
            found, depth = kind, len(point.parts)
    return found


def _fitting() -> int:
    """One for each core and GB of memory, 4 at most."""
    if sys.platform != "linux":
        return 1
    memory = min(
        os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        _limit("memory.max", "memory/memory.limit_in_bytes"),
    )
    return max(1, min(4, _cores(), round(memory / 1e9)))


def _cores() -> int:
    """Those a container may use: whole ones, 1 at least."""
    allowed = len(os.sched_getaffinity(0))
    try:
        quota, period = (_LIMITS / "cpu.max").read_text(encoding="ascii").split()
        return min(allowed, max(1, int(quota) // int(period)))
    except (OSError, ValueError):
        # No file, or no limit: "max".
        return allowed


def _limit(*names: str) -> float:
    """The limit of the container in the first of these files that there is."""
    for name in names:
        try:
            return int((_LIMITS / name).read_text(encoding="ascii"))
        except (OSError, ValueError):
            continue
    return math.inf


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m cerebrum.serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    asked = parser.parse_args()
    number = processes(get_settings())
    if number == 1:
        uvicorn.run(
            "cerebrum.main:app",
            host=asked.host,
            port=asked.port,
            timeout_keep_alive=_KEEP_IDLE,
        )
        return
    config = uvicorn.Config(
        "cerebrum.main:app",
        host=asked.host,
        port=asked.port,
        workers=number,
        timeout_keep_alive=_KEEP_IDLE,
        # One that doesn't answer for so long is ended and started again. A busy
        # machine can keep it waiting for more than the usual 5 seconds. Not more: one
        # that ends just as it is asked is noticed only then.
        timeout_worker_healthcheck=15,
    )
    supervisor = Multiprocess(config, sockets=[config.bind_socket()])
    supervisor.run()
    # `uvicorn.run` would end as if all went well.
    if any(one.exitcode == STARTUP_FAILURE for one in supervisor.processes):
        sys.exit(STARTUP_FAILURE)


if __name__ == "__main__":
    main()
