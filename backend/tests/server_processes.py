"""Several real servers on one database and the same folders."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx2 as httpx


def _free_port() -> int:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return int(taken.getsockname()[1])


@contextmanager
def _server(log: Path, env: dict[str, str]) -> Iterator[httpx.Client]:
    port = _free_port()
    command = [sys.executable, "-m", "cerebrum.serve"]
    with (
        log.open("w") as output,
        subprocess.Popen(
            [*command, "--host", "127.0.0.1", "--port", str(port)],
            stdout=output,
            stderr=output,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join(sys.path),
                "CEREBRUM_PROCESSES": "1",
                **env,
            },
        ) as process,
        httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=30, trust_env=False
        ) as client,
    ):
        try:
            deadline = time.monotonic() + 60
            while not _answers(client):
                assert process.poll() is None, log.read_text()
                assert time.monotonic() < deadline, log.read_text()
                time.sleep(0.05)
            yield client
            process.terminate()
            process.wait(30)
            assert "Application shutdown complete" in log.read_text()
            assert "Traceback" not in log.read_text(), log.read_text()
        finally:
            process.kill()


def _answers(client: httpx.Client) -> bool:
    try:
        return client.get("/api/health").status_code == 200
    except httpx.TransportError:
        return False


@contextmanager
def servers(folder: Path, number: int = 2, **env: str) -> Iterator[list[httpx.Client]]:
    """Clients of `number` servers that are up."""
    with ExitStack() as stack:
        yield [
            stack.enter_context(_server(folder / f"server-{n}.log", env))
            for n in range(number)
        ]
