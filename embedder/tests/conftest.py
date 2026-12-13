from __future__ import annotations

import os
from pathlib import Path

import pytest

from cerebrum_embedder.engine import MODEL_FILE, TOKENIZER_FILE

ROOT = Path(__file__).parent.parent
MODEL_DIR = Path(
    os.environ.get("EMBEDDER_MODEL_DIR") or ROOT / "models" / "multilingual-e5-small"
)
HAS_MODEL = (MODEL_DIR / MODEL_FILE).is_file() and (
    MODEL_DIR / TOKENIZER_FILE
).is_file()

needs_model = pytest.mark.skipif(
    not HAS_MODEL,
    reason=f"model not downloaded to {MODEL_DIR}: run scripts/download_model.py",
)
