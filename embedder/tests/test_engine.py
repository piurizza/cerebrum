"""The real model through the engine. Skipped when the model files are absent
(fetch them with `python scripts/download_model.py models/multilingual-e5-small`)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from conftest import MODEL_DIR, ROOT, needs_model

from cerebrum_embedder.engine import (
    MODEL_NAME,
    Engine,
    ModelMissingError,
    default_threads,
)


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(MODEL_DIR, threads=2)


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_the_reported_model_name_matches_the_pin() -> None:
    pin = json.loads((ROOT / "model_pin.json").read_text(encoding="utf-8"))
    assert pin["name"] == MODEL_NAME
    names = {entry["name"] for entry in pin["files"]}
    assert names == {"model.onnx", "sentencepiece.bpe.model"}
    for entry in pin["files"]:
        assert len(entry["sha256"]) == 64
        assert pin["revision"] in entry["url"]


def test_a_missing_model_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError, match="download_model"):
        Engine(tmp_path)


def test_default_threads_is_at_least_one() -> None:
    assert default_threads() >= 1


@needs_model
def test_vectors_are_unit_length_with_384_dimensions(engine: Engine) -> None:
    result = engine.embed(["query: ciao", "passage: " + "parola " * 800])
    assert engine.dimensions == 384
    for item in result:
        assert len(item.vector) == 384
        assert math.sqrt(sum(v * v for v in item.vector)) == pytest.approx(
            1.0, abs=1e-4
        )
    assert result[0].tokens < result[1].tokens == 512


@needs_model
def test_a_text_s_vector_does_not_depend_on_its_batch(engine: Engine) -> None:
    texts = ["passage: uno", "passage: " + "due tre quattro " * 30, "query: cinque"]
    together = engine.embed(texts)
    for text, item in zip(texts, together, strict=True):
        alone = engine.embed([text])[0]
        assert alone.vector == item.vector


@needs_model
def test_italian_and_english_with_one_meaning_are_closer_than_unrelated(
    engine: Engine,
) -> None:
    italian, english, cake, hiking = (
        item.vector
        for item in engine.embed(
            [
                "query: Il rilascio in produzione è fallito",
                "query: The production deploy failed",
                "query: La ricetta della torta di mele",
                "query: Hiking trails in the Dolomites",
            ]
        )
    )
    assert _cosine(italian, english) > _cosine(cake, hiking)
    assert _cosine(italian, english) > _cosine(italian, hiking)
    assert _cosine(italian, english) > _cosine(english, cake)


@needs_model
def test_a_query_finds_the_passage_in_the_other_language(engine: Engine) -> None:
    deploy, pie, query = (
        item.vector
        for item in engine.embed(
            [
                "passage: Deploy failures\nThe production deploy failed on Friday.",
                "passage: Apple pie\nPeel the apples, then add sugar and butter.",
                "query: perché il rilascio è andato male",
            ]
        )
    )
    assert _cosine(query, deploy) > _cosine(query, pie)


@needs_model
def test_the_prefix_changes_the_vector(engine: Engine) -> None:
    as_query, as_passage = (
        item.vector for item in engine.embed(["query: deploy", "passage: deploy"])
    )
    assert _cosine(as_query, as_passage) < 0.999
