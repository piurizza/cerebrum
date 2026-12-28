"""Starts the server: `python -m cerebrum.serve`, with several processes when
`CEREBRUM_PROCESSES` says so (`duties.py`, `following.py`)."""

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn
from uvicorn.config import STARTUP_FAILURE
from uvicorn.supervisors import Multiprocess

from cerebrum.notes import file_lock
from cerebrum.settings import Settings, get_settings

logger = logging.getLogger(__name__)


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
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return max(1, min(4, len(os.sched_getaffinity(0)), round(memory / 1e9)))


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
