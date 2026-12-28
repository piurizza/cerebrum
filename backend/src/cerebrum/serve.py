"""Starts the server: `python -m cerebrum.serve`, with several processes when
`CEREBRUM_PROCESSES` says so (`duties.py`, `following.py`)."""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from pathlib import Path

import uvicorn
from uvicorn.config import STARTUP_FAILURE
from uvicorn.supervisors import Multiprocess

from cerebrum.notes import file_lock
from cerebrum.settings import Settings, get_settings

logger = logging.getLogger(__name__)

# What the container may use, as the system says it inside.
_LIMITS = Path("/sys/fs/cgroup")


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
    return wanted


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
        uvicorn.run("cerebrum.main:app", host=asked.host, port=asked.port)
        return
    config = uvicorn.Config(
        "cerebrum.main:app",
        host=asked.host,
        port=asked.port,
        workers=number,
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
