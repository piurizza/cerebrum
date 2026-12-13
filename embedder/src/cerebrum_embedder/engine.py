"""The model: texts in, unit-length vectors out.

One onnxruntime session for the whole process, with its memory arena off and
its thread pool capped, so the service holds a steady, small amount of
memory next to the other containers. Texts are run one at a time: the int8
model scales its activations per call, so a vector would otherwise depend on
the texts it was batched with. Texts go through the model one after another
(a lock), because two at once would only fight over the same cores; the
lock is taken per text, so a query does not wait out a whole batch.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray

from cerebrum_embedder.tokenizer import Tokenizer

# What the API reports as the model; the same as `name` in model_pin.json
# (a test keeps them equal).
MODEL_NAME = "intfloat/multilingual-e5-small"
MODEL_FILE = "model.onnx"
TOKENIZER_FILE = "sentencepiece.bpe.model"


class ModelMissingError(RuntimeError):
    """A model file is not in the model folder."""


@dataclass(frozen=True)
class Embedding:
    vector: list[float]
    tokens: int


def default_threads() -> int:
    """Half the cores this process may use, at least one: the embedder
    shares the machine with the notes server."""
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:  # not Linux
        cores = os.cpu_count() or 2
    return max(1, cores // 2)


class Engine:
    def __init__(self, model_dir: Path, threads: int | None = None) -> None:
        for name in (MODEL_FILE, TOKENIZER_FILE):
            if not (model_dir / name).is_file():
                raise ModelMissingError(
                    f"{model_dir / name} is missing; run scripts/download_model.py"
                )
        self.threads = threads if threads and threads > 0 else default_threads()
        self.tokenizer = Tokenizer(model_dir / TOKENIZER_FILE)
        # Nothing leaves this container: no usage telemetry from the runtime.
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        # A parked thread, not a spinning one, between calls: idle, the
        # service must cost nothing.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._session = ort.InferenceSession(
            str(model_dir / MODEL_FILE), options, providers=["CPUExecutionProvider"]
        )
        self._input_names = {item.name for item in self._session.get_inputs()}
        self._lock = threading.Lock()
        self.dimensions = int(self._session.get_outputs()[0].shape[-1])

    def embed(self, texts: Sequence[str]) -> list[Embedding]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> Embedding:
        ids = self.tokenizer.encode(text)
        input_ids = np.array([ids], dtype=np.int64)
        feed: dict[str, Any] = {
            "input_ids": input_ids,
            "attention_mask": np.ones_like(input_ids),
        }
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = np.zeros_like(input_ids)
        # One text at a time through the model, not one request: a search's
        # query waits for at most one passage of a background batch, not
        # the whole batch, before its turn.
        with self._lock:
            hidden = self._session.run(None, feed)[0]
        return Embedding(_pool(hidden).tolist(), len(ids))


def _pool(hidden: NDArray[np.floating[Any]]) -> NDArray[np.float32]:
    """Mean of the token vectors (one text, no padding), then unit length."""
    mean = hidden[0].astype(np.float32).mean(axis=0)
    norm = max(float(np.linalg.norm(mean)), 1e-12)
    return np.asarray(mean / norm, dtype=np.float32)
