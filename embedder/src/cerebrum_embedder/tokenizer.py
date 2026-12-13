"""Text to the token ids the e5 model was trained on.

The model uses XLM-RoBERTa's vocabulary. Its sentencepiece file numbers the
pieces `<unk>=0, <s>=1, </s>=2`, then the vocabulary from 3; the model's own
numbering (fairseq's, which the Hugging Face tokenizer applies) is
`<s>=0, <pad>=1, </s>=2, <unk>=3`, then every sentencepiece piece moved up
by one. This module converts, adds `<s>` and `</s>` around the text, and
cuts the text to the model's 512 positions. The ids equal what the Hugging
Face `tokenizers` library gives for the same text (see tests/test_tokenizer.py).
"""

from __future__ import annotations

from pathlib import Path

import sentencepiece

BOS_ID = 0
PAD_ID = 1
EOS_ID = 2
UNK_ID = 3
# Sentencepiece ids from 1 up are shifted by one in the model's numbering;
# id 0 is the unknown piece.
_FAIRSEQ_OFFSET = 1
# The piece for a lone "▁": the whitespace the Hugging Face tokenizer keeps at
# the end of a text, where sentencepiece drops it.
_SPACE_PIECE = 5
# The model's input limit, `<s>` and `</s>` included.
MAX_TOKENS = 512


class Tokenizer:
    def __init__(self, model_file: Path) -> None:
        self._sp = sentencepiece.SentencePieceProcessor()
        self._sp.Load(str(model_file))

    def encode(self, text: str) -> list[int]:
        """`<s>`, the pieces of `text` (as many as fit), `</s>`."""
        pieces = self._sp.EncodeAsIds(text)
        if self._ends_in_space(text):
            pieces.append(_SPACE_PIECE)
        ids = [
            piece + _FAIRSEQ_OFFSET if piece != 0 else UNK_ID
            for piece in pieces[: MAX_TOKENS - 2]
        ]
        return [BOS_ID, *ids, EOS_ID]

    def _ends_in_space(self, text: str) -> bool:
        """Whether the Hugging Face tokenizer ends `text` with a "▁" piece:
        its normalizer turns any trailing whitespace (spaces, newlines,
        no-break and zero-width spaces) into one space
        and keeps it, while sentencepiece trims it. Asked of sentencepiece's
        own normalizer, with a letter on each side so both ends are kept."""
        if not text:
            return False
        normalized = self._sp.Normalize("a" + text + "x")
        # "▁" (the dummy prefix), "a", the text, "x".
        inner = normalized[2:-1]
        return bool(inner.endswith("\u2581"))
