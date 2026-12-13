# Cerebrum's optional embeddings service: an OpenAI-compatible
# /v1/embeddings endpoint running a small multilingual model on the CPU.
# Started by the `semantic` compose profile; see docker-compose.yml.

# Python 3.11 in both stages: the final image is distroless Debian 12, whose
# interpreter is 3.11, and the packages are copied across as plain files, so
# the compiled wheels and the bytecode must be for that same minor version.
FROM ghcr.io/astral-sh/uv:python3.11-bookworm-slim AS build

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

# Only what the service needs at run time stays in the packages. Each cut was
# checked against the test suite and a container run:
#  - libonnxruntime.so: the Python module does not link it (readelf shows no
#    NEEDED entry for it; the module carries the runtime itself);
#  - the packages' own tests and the type stubs;
#  - onnxruntime's model tools, which `import onnxruntime` never loads.
RUN SP=/app/.venv/lib/python3.11/site-packages \
    && rm -f "$SP"/onnxruntime/capi/libonnxruntime.so* \
    && rm -rf "$SP"/onnxruntime/tools "$SP"/onnxruntime/transformers \
              "$SP"/onnxruntime/quantization "$SP"/onnxruntime/datasets \
    && find "$SP" -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + \
    && find "$SP" -name '*.pyi' -delete

# No shell, no package manager, no root: the base holds the interpreter and
# its libraries and nothing else. `:nonroot` runs as uid 65532, and the
# service writes nothing, so it needs no rights.
FROM gcr.io/distroless/python3-debian12:nonroot

WORKDIR /app
COPY --from=build /app/.venv/lib/python3.11/site-packages /app/site-packages
COPY --from=build /model /app/model
COPY src/ src/

ENV PYTHONPATH="/app/src:/app/site-packages" \
    PYTHONUNBUFFERED=1 \
    EMBEDDER_MODEL_DIR=/app/model \
    # glibc's malloc keeps freed memory per thread. Each embedding allocates
    # and frees its working buffers, which grew the process from 250 MB to
    # over 600 MB in a measured run. One arena and buffers over 1 MB handed
    # straight back keep it near 270 MB, at no measurable cost in speed.
    MALLOC_ARENA_MAX=1 \
    MALLOC_MMAP_THRESHOLD_=1048576 \
    MALLOC_TRIM_THRESHOLD_=1048576

# Inside the compose network only; the compose file publishes no port.
EXPOSE 8000
# Exec form with the interpreter's full path: there is no shell to run it.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["/usr/bin/python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"]
ENTRYPOINT ["/usr/bin/python3", "-m", "cerebrum_embedder"]
