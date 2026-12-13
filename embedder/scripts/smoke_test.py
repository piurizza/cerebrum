"""Ask a running embedder for one embedding and check what comes back.

    python smoke_test.py [base-url]        (default http://127.0.0.1:8000)

CI pipes this into `python -` inside the built image (which has Python and
nothing else) and into the backend container, so it uses the standard
library only. Exits non-zero, with the reason, when `/health` or
`/v1/embeddings` is not what the notes server expects: 384 numbers,
normalised to length 1.
"""

from __future__ import annotations

import json
import math
import sys
import urllib.request

DIMENSIONS = 384
SENTENCE = "passage: Cerebrum finds notes by what they mean."


def _get_json(url: str) -> dict[str, object]:
    with urllib.request.urlopen(url, timeout=30) as response:
        payload: dict[str, object] = json.load(response)
    return payload


def main(argv: list[str]) -> None:
    base = (argv[1] if len(argv) > 1 else "http://127.0.0.1:8000").rstrip("/")

    health = _get_json(f"{base}/health")
    if health.get("status") != "ok" or health.get("dimensions") != DIMENSIONS:
        raise SystemExit(f"unexpected /health answer: {health}")

    request = urllib.request.Request(
        f"{base}/v1/embeddings",
        data=json.dumps({"model": "ignored", "input": [SENTENCE]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        body = json.load(response)
    vector = body["data"][0]["embedding"]
    norm = math.sqrt(sum(value * value for value in vector))
    if len(vector) != DIMENSIONS:
        raise SystemExit(f"expected {DIMENSIONS} numbers, got {len(vector)}")
    if not math.isclose(norm, 1.0, abs_tol=0.01):
        raise SystemExit(f"expected a vector of length 1, got {norm}")
    print(f"ok: {len(vector)} dimensions, norm {norm:.4f}")


if __name__ == "__main__":
    main(sys.argv)
