"""Nearest notes to a query vector, over the `note_vectors` table.

The distance is cosine distance (0 for the same direction, 2 for opposite).
With sqlite-vec loaded the database computes it; without (a dev machine
whose Python cannot load extensions, some test hosts), plain Python does,
over the same rows. Both give the same order; equal distances go by path.
"""

from __future__ import annotations

import math
import sys
from array import array
from operator import mul

from cerebrum.index.db import distance_engine
from cerebrum.index.index_file import IndexFile, read_rows
from cerebrum.search.embeddings import Vector

_SQL_VEC_NEAREST = """
    SELECT path, vec_distance_cosine(vector, ?) AS distance
    FROM note_vectors
    WHERE model = ? AND vector IS NOT NULL AND length(vector) = ?
    ORDER BY distance, path
    LIMIT ?
"""

_ROWS = "SELECT path, vector FROM note_vectors WHERE model = ? AND vector IS NOT NULL"


def to_blob(vector: Vector) -> bytes:
    """The bytes stored in `note_vectors.vector` and read by sqlite-vec:
    little-endian float32."""
    if sys.byteorder == "big":  # pragma: no cover
        swapped = array("f", vector)
        swapped.byteswap()
        return swapped.tobytes()
    return vector.tobytes()


def from_blob(blob: bytes) -> Vector:
    vector: Vector = array("f")
    vector.frombytes(blob)
    if sys.byteorder == "big":  # pragma: no cover
        vector.byteswap()
    return vector


def nearest_paths(
    index: IndexFile, query: Vector, model: str, limit: int | None
) -> list[tuple[str, float]]:
    """The `limit` notes (or all) whose vector (made by `model`) is closest
    to `query`, as `(path, cosine distance)`, nearest first. A note with no
    vector (not embedded yet, or its embedding failed) or one made by
    another model is not a candidate; a stored vector of another length
    is skipped."""
    if (limit is not None and limit <= 0) or not any(query):
        return []
    if distance_engine(index) == "sqlite-vec":
        return _nearest_sqlite_vec(index, query, model, limit)
    return _nearest_python(index, query, model, limit)


def _nearest_sqlite_vec(
    index: IndexFile, query: Vector, model: str, limit: int | None
) -> list[tuple[str, float]]:
    with index.reading() as conn:
        rows = read_rows(
            conn,
            _SQL_VEC_NEAREST,
            (
                to_blob(query),
                model,
                len(query) * query.itemsize,
                -1 if limit is None else limit,
            ),
        )
    return [(row["path"], float(row["distance"])) for row in rows]


def _cosine_distance(a: Vector, b: Vector, norm_a: float) -> float:
    norm_b = math.sqrt(sum(map(mul, b, b)))
    if norm_b == 0:
        # A stored zero vector has no direction: distance 1, never nearest.
        return 1.0
    dot: float = sum(map(mul, a, b))
    return 1.0 - dot / (norm_a * norm_b)


def _nearest_python(
    index: IndexFile, query: Vector, model: str, limit: int | None
) -> list[tuple[str, float]]:
    with index.reading() as conn:
        rows = conn.execute(_ROWS, (model,)).fetchall()
    norm_a = math.sqrt(sum(map(mul, query, query)))
    scored: list[tuple[float, str]] = []
    for row in rows:
        # Same filter as `length(vector) = ?` in the SQL above.
        if len(row["vector"]) != len(query) * query.itemsize:
            continue
        stored = from_blob(row["vector"])
        scored.append((_cosine_distance(query, stored, norm_a), row["path"]))
    scored.sort()
    return [(path, distance) for distance, path in scored[:limit]]
