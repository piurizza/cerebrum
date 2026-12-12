"""The embeddings settings: the URL, model and timeout validators."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cerebrum.settings import Settings


def _embeddings_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("AUTH_SETUP_TOKEN", "y" * 32)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings()


def test_embeddings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "CEREBRUM_EMBEDDINGS_URL",
        "CEREBRUM_EMBEDDINGS_MODEL",
        "CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS",
        "CEREBRUM_EMBEDDINGS_QUERY_PREFIX",
        "CEREBRUM_EMBEDDINGS_PASSAGE_PREFIX",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = _embeddings_settings(monkeypatch)
    assert settings.cerebrum_embeddings_url is None
    assert settings.cerebrum_embeddings_model == "intfloat/multilingual-e5-small"
    assert settings.cerebrum_embeddings_timeout_seconds == 20.0
    assert settings.cerebrum_embeddings_query_prefix == "query: "
    assert settings.cerebrum_embeddings_passage_prefix == "passage: "


@pytest.mark.parametrize("value", ["0", "0.0", "-1", "-0.5"])
def test_embeddings_timeout_must_be_above_zero(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValidationError, match="TIMEOUT_SECONDS must be above 0"):
        _embeddings_settings(monkeypatch, CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS=value)


@pytest.mark.parametrize(
    ("value", "expected"), [("0.5", 0.5), ("20", 20.0), ("90", 90.0)]
)
def test_embeddings_timeout_accepts_a_positive_number(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: float
) -> None:
    settings = _embeddings_settings(
        monkeypatch, CEREBRUM_EMBEDDINGS_TIMEOUT_SECONDS=value
    )
    assert settings.cerebrum_embeddings_timeout_seconds == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", "intfloat/multilingual-e5-small"),
        ("   ", "intfloat/multilingual-e5-small"),
        ("  nomic-embed-text  ", "nomic-embed-text"),
        ("BAAI/bge-m3", "BAAI/bge-m3"),
    ],
)
def test_embeddings_model_blank_means_the_default(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: str
) -> None:
    settings = _embeddings_settings(monkeypatch, CEREBRUM_EMBEDDINGS_MODEL=value)
    assert settings.cerebrum_embeddings_model == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://embedder:8000", "http://embedder:8000"),
        ("http://embedder:8000/", "http://embedder:8000"),
        ("https://api.example.com/v1//", "https://api.example.com/v1"),
        ("  http://localhost:11434  ", "http://localhost:11434"),
        ("", None),
        ("   ", None),
    ],
)
def test_embeddings_url_is_trimmed_and_blank_means_off(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: str | None
) -> None:
    settings = _embeddings_settings(monkeypatch, CEREBRUM_EMBEDDINGS_URL=value)
    assert settings.cerebrum_embeddings_url == expected


@pytest.mark.parametrize("value", ["embedder:8000", "ftp://embedder", "/v1/embeddings"])
def test_embeddings_url_must_be_http_or_https(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with pytest.raises(ValidationError, match="http:// or https://"):
        _embeddings_settings(monkeypatch, CEREBRUM_EMBEDDINGS_URL=value)
