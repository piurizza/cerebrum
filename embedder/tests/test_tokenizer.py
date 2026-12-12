"""The sentencepiece tokenizer gives the ids the Hugging Face tokenizer does.

`fixtures/tokenizer_parity.json` holds texts and the ids the model's own
`tokenizer.json` (Hugging Face `tokenizers`, truncation at 512) produced for
them, generated once outside this project: the embedder does not depend on
`tokenizers`. Skipped when the sentencepiece model is absent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import MODEL_DIR, needs_model

from cerebrum_embedder.engine import TOKENIZER_FILE
from cerebrum_embedder.tokenizer import BOS_ID, EOS_ID, MAX_TOKENS, UNK_ID, Tokenizer

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "tokenizer_parity.json").read_text(
        encoding="utf-8"
    )
)


@pytest.fixture(scope="module")
def tokenizer() -> Tokenizer:
    return Tokenizer(MODEL_DIR / TOKENIZER_FILE)


@needs_model
@pytest.mark.parametrize("case", CASES, ids=[repr(c["text"][:30]) for c in CASES])
def test_ids_equal_the_hugging_face_tokenizer(
    tokenizer: Tokenizer, case: dict[str, object]
) -> None:
    assert tokenizer.encode(str(case["text"])) == case["ids"]


@needs_model
def test_special_tokens_and_the_fairseq_offset(tokenizer: Tokenizer) -> None:
    ids = tokenizer.encode("query: ciao")
    assert ids[0] == BOS_ID == 0
    assert ids[-1] == EOS_ID == 2
    # Every sentencepiece id moves up by one in the model's numbering.
    pieces = tokenizer._sp.EncodeAsIds("query: ciao")  # pylint: disable=protected-access
    assert ids[1:-1] == [piece + 1 for piece in pieces]


@needs_model
def test_empty_text_is_just_the_two_special_tokens(tokenizer: Tokenizer) -> None:
    assert tokenizer.encode("") == [BOS_ID, EOS_ID]


@needs_model
def test_long_text_is_cut_to_512_with_the_end_token(tokenizer: Tokenizer) -> None:
    ids = tokenizer.encode("parola " * 5_000)
    assert len(ids) == MAX_TOKENS
    assert ids[0] == BOS_ID and ids[-1] == EOS_ID


@needs_model
def test_unknown_pieces_map_to_the_unk_id(tokenizer: Tokenizer) -> None:
    # No sentencepiece-vocabulary piece covers this private-use character.
    ids = tokenizer.encode("a\U0010fffdb")
    assert UNK_ID in ids
