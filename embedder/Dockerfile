# Cerebrum's optional embeddings service: an OpenAI-compatible
# /v1/embeddings endpoint running a small multilingual model on the CPU.
# Started by the `semantic` compose profile; see docker-compose.yml.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build

WORKDIR /app
# `copy`, not uv's default hardlink: the cache mount below is a separate
# filesystem from /app.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# The model (about 120 MB) is fetched here, with every file's checksum
# verified against the pin, and copied into the final image: the service
# then starts without a network. It sits before the dependency install so a
# lockfile change does not download it again; only a new pin does. The
# script is standard library only.
COPY scripts/download_model.py scripts/download_model.py
COPY model_pin.json model_pin.json
RUN python3 scripts/download_model.py /model

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

FROM python:3.12-slim-bookworm

WORKDIR /app
# A user of its own: the service writes nothing, so it needs no rights.
RUN useradd --system --no-create-home --uid 10001 embedder
COPY --from=build /app/.venv /app/.venv
COPY --from=build /model /app/model
COPY src/ src/

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    PYTHONUNBUFFERED=1 \
    EMBEDDER_MODEL_DIR=/app/model \
    # glibc's malloc keeps freed memory per thread. Each embedding allocates
    # and frees its working buffers, which grew the process from 250 MB to
    # over 600 MB in a measured run. One arena and buffers over 1 MB handed
    # straight back keep it near 270 MB, at no measurable cost in speed.
    MALLOC_ARENA_MAX=1 \
    MALLOC_MMAP_THRESHOLD_=1048576 \
    MALLOC_TRIM_THRESHOLD_=1048576

USER embedder
# Inside the compose network only; the compose file publishes no port.
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"]
CMD ["python", "-m", "cerebrum_embedder"]
