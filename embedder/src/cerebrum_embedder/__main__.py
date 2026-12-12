"""`python -m cerebrum_embedder`: load the model, then serve.

Settings, from the environment:
  EMBEDDER_MODEL_DIR  folder with the model files (default /app/model)
  EMBEDDER_THREADS    threads for one inference (default: half the cores)
  EMBEDDER_HOST       address to listen on (default 0.0.0.0)
  EMBEDDER_PORT       port (default 8000)
"""

from __future__ import annotations

import logging
import os
import signal
import threading
from pathlib import Path

from cerebrum_embedder.engine import MODEL_NAME, Engine
from cerebrum_embedder.server import make_server

logger = logging.getLogger("cerebrum_embedder")


def _threads() -> int | None:
    raw = os.environ.get("EMBEDDER_THREADS", "").strip()
    return int(raw) if raw else None


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    model_dir = Path(os.environ.get("EMBEDDER_MODEL_DIR") or "/app/model")
    # The model loads before the port opens, so /health answering means
    # embeddings work.
    engine = Engine(model_dir, _threads())
    host = os.environ.get("EMBEDDER_HOST") or "0.0.0.0"
    port = int(os.environ.get("EMBEDDER_PORT") or 8000)
    server = make_server(host, port, engine, MODEL_NAME, engine.dimensions)
    # `shutdown` waits for the serving loop, so it runs off the signal's thread.
    signal.signal(
        signal.SIGTERM,
        lambda *_: threading.Thread(target=server.shutdown, daemon=True).start(),
    )
    logger.info(
        "serving %s (%d dimensions, %d threads) on %s:%d",
        MODEL_NAME,
        engine.dimensions,
        engine.threads,
        host,
        port,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
