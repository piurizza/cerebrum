from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cerebrum.index.search_query import fts_query, parse_query, tags_match

# Shared with frontend/src/lib/tagQuery.test.ts, so the search box and the
# server parse the same query the same way.
_CASES: dict[str, Any] = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "tag-query.json").read_text(
        encoding="utf-8"
    )
)


def _case_ids(kind: str) -> list[str]:
    return [case["name"] for case in _CASES[kind]]


@pytest.mark.parametrize("case", _CASES["parse"], ids=_case_ids("parse"))
def test_shared_parse_cases(case: dict[str, Any]) -> None:
    parsed = parse_query(case["query"])

    assert parsed.text == case["text"]
    assert list(parsed.include) == case["include"]
    assert list(parsed.exclude) == case["exclude"]


@pytest.mark.parametrize("case", _CASES["match"], ids=_case_ids("match"))
def test_shared_match_cases(case: dict[str, Any]) -> None:
    assert tags_match(case["note"], case["query"]) is case["expected"]


def test_every_included_tag_must_match_and_no_excluded_one() -> None:
    parsed = parse_query("#a #b -#c")

    assert parsed.matches(["a", "b/x"])
    assert not parsed.matches(["a"])
    assert not parsed.matches(["a", "b", "c/old"])


def test_no_tags_matches_every_note() -> None:
    assert parse_query("bread").matches([])


@pytest.mark.parametrize(
    ("text", "any_word", "every_word"),
    [
        (
            "garden shed",
            '("garden"* OR "garden") OR ("shed"* OR "shed")',
            '("garden"* OR "garden") AND ("shed"* OR "shed")',
        ),
        ("", "", ""),
        ("- !", "", ""),
        # Quoted words are one phrase, in both queries.
        (
            '"garden shed" pot',
            '("pot"* OR "pot") OR "garden shed"',
            '("pot"* OR "pot") AND "garden shed"',
        ),
        ("“garden shed”", '"garden shed"', '"garden shed"'),
        (
            "„garden shed!“ und „key“",
            '("und"* OR "und") OR "garden shed!" OR "key"',
            None,
        ),
        ("«garden shed»", '"garden shed"', '"garden shed"'),
        ('"a" "b"', '"a" OR "b"', '"a" AND "b"'),
        ('"one OR* NEAR(two)"', '"one OR* NEAR(two)"', '"one OR* NEAR(two)"'),
        # Quotes that hold no words, or don't close, or are inch marks.
        ('"" "--" pot', '("pot"* OR "pot")', '("pot"* OR "pot")'),
        (
            "keys payment",
            '("keys"* OR "keye"* OR "keys") OR ("payment"* OR "pay" OR "payment")',
            '("keys"* OR "keye"* OR "keys") AND ("payment"* OR "pay" OR "payment")',
        ),
        (
            '"garden shed',
            '("garden"* OR "garden") OR ("shed"* OR "shed")',
            '("garden"* OR "garden") AND ("shed"* OR "shed")',
        ),
        ('6" and 8"', '"6"* OR "and"* OR "8"*', '"6"* AND "and"* AND "8"*'),
        # An id is added to the any-word query only.
        ("ABC-123", '"ABC"* OR "123"*' + ' OR "ABC-123"' * 10, '"ABC"* AND "123"*'),
        ("!245", '"245"*' + ' OR "!245"' * 10, '"245"*'),
        (
            "(v0.8.0).",
            '"v0"* OR "8"* OR "0"*' + ' OR "v0.8.0"' * 10,
            '"v0"* AND "8"* AND "0"*',
        ),
        ('"see ABC-123"', '"see ABC-123"', '"see ABC-123"'),
        # No digit, or nothing joined: plain words.
        (
            "read-only",
            '("read"* OR "read") OR ("only"* OR "only")',
            '("read"* OR "read") AND ("only"* OR "only")',
        ),
        (
            "2024 abc123",
            '("2024"* OR "2024") OR ("abc123"* OR "abc123")',
            '("2024"* OR "2024") AND ("abc123"* OR "abc123")',
        ),
        ('"a\0b"', '"a b"', '"a b"'),
        ('"a\ud800b"', '"a b"', '"a b"'),
    ],
)
def test_the_full_text_query(text: str, any_word: str, every_word: str | None) -> None:
    assert fts_query(text) == any_word
    if every_word is not None:
        assert fts_query(text, match_all=True) == every_word


def test_only_so_many_ids_of_a_sane_length_are_looked_up_as_phrases() -> None:
    assert f'"{"T-1-" * 15}T"' in fts_query("T-1-" * 15 + "T")
    assert '"T-1-T' not in fts_query("T-1-" * 1000)

    many = fts_query(" ".join(f"AB-{n}" for n in range(1000)))
    assert '"AB-19"' in many
    assert '"AB-20"' not in many


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("cat", '("cat"* OR "cat")'),
        ("deploying", '("deploying"* OR "deploye"* OR "deploying")'),
        # In a longer query only those of letters and digits.
        ("plan for q3", '"plan"* OR "for"* OR ("q3"* OR "q3")'),
        ("plan for room 3", '"plan"* OR "for"* OR "room"* OR "3"*'),
        # An id counts as a whole, not its parts.
        ("API-12 plan", '"API"* OR "12"* OR "plan"*' + ' OR "API-12"' * 10),
    ],
)
def test_some_words_count_again_without_their_longer_ones(
    text: str, query: str
) -> None:
    assert fts_query(text) == query


def test_only_so_many_words_count_again() -> None:
    query = fts_query(" ".join(f"q{n}" for n in range(1000)))
    assert '("q19"* OR "q19")' in query
    assert '("q20"*' not in query
