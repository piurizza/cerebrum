from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from cerebrum.notes.date_format import format_date

_CASES = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "date-format.json").read_text("utf-8")
)


@pytest.mark.parametrize("case", _CASES, ids=[case["format"] for case in _CASES])
def test_a_date_is_written_as_the_format_says(case: dict[str, str]) -> None:
    assert format_date(case["format"], datetime(2026, 9, 5, 8, 4)) == case["text"]


def test_a_long_word_that_is_almost_a_date_takes_no_time() -> None:
    word = "M" * 90 + "x"
    assert format_date(word, datetime(2026, 9, 5)) == word
