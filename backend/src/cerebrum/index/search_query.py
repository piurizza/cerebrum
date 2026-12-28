"""The search query language shared by `GET /api/search`, the MCP
`search-notes` tool and the sidebar search box
(frontend/src/lib/tagQuery.ts): `#tag` keeps notes carrying that tag (or a
tag nested under it, `#work` -> `work/clientA`), `-#tag` drops them, and
`#"two words"` quotes a tag with a space. `status:open` and `due<2027-01-15`
keep notes by their frontmatter, `-status:open` drops them; only where a note
has the key, so that a time or an address in the text stays one, and so only
the server can tell (the search box sends them as they are). Everything else is
left as text for the full-text search, which `fts_query` writes. Both sides run
the cases in fixtures/tag-query.json, so they can't drift apart."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

import yaml

# A tag starts the query or follows whitespace, so `pre#fix` stays a word,
# and needs something besides digits, so `issue #42` stays words (as in
# Obsidian). An unterminated quote runs to the end of the query.
_TAG_TOKEN = re.compile(r'(?<!\S)(-?)#(?:"([^"]*)"?|([^\s"]*[^\s"\d][^\s"]*))')
_PROPERTY_TOKEN = re.compile(
    r'(?<!\S)(-?)([^\s":<>#-][^\s":<>]*)(<=|>=|[:<>])(?:"([^"]*)"?|([^\s"]+))'
)
# Their text is searched already, by its words. As filters they would need the
# whole of it.
_TEXT_KEYS = frozenset({"title", "description"})
# What YAML reads as true, false or a number though it is written another way:
# `yes`, `10:30`, `01234`. A note's value is indexed as YAML read it.
_YAML_SCALAR = re.compile(r"yes|no|on|off|[-+]?[0-9][0-9_:.a-fox]{0,40}")
# More filters than anyone types: SQLite takes only so many in one query.
_MOST_FILTERS = 20
# Words in quotes, of any language's kind. The quotes must stand outside a
# word: those of `6" and 8" pipes` are inch marks.
_QUOTED = re.compile(r'(?<!\w)["“”„«»]([^"“”„«»]*)["“”„«»](?!\w)')
# Letters and digits joined as in `ABC-123` or `v0.8.0`, or marked as in `!245`.
_JOINED = re.compile(r"(?<!\w)[#!]?[^\W_]+(?:[-_#!./]+[^\W_]+)*")
# How many times an id counts, as `bm25` adds up a repeated term. Once was not
# enough: a long note that holds `v0.8.0` ranked below a short one titled
# "Room 8".
ID_WEIGHT = 10
# In a query of more words than this, only a word such as `q3` counts more by
# itself: elsewhere it made "how", "the" and any number weigh more than the topic.
_FEW_WORDS = 2
# Longer ones are not ids, and a query holds no more than so many: looking up a
# phrase of thousands of words that every note has keeps the index busy for
# seconds.
_LONGEST_ID = 64
_MOST_IDS = 20
# A word on a vowel and `y`, with the endings the index drops, and one with
# "ment" after it.
_KEEPS_Y = re.compile(r"(\w*[aeiou]y)(?:s|ed|ing)?", re.IGNORECASE)
_HAS_Y = re.compile(r"(\w*[aeiou]y)ments?", re.IGNORECASE)
# What SQLite can't take in a query: it ends at a NUL, and half a surrogate
# pair is no text.
_UNUSABLE = re.compile("[\0\ud800-\udfff]")


def normalize_tag(tag: str) -> str:
    """One leading `#` and any outer `/` dropped, trimmed, lower-cased --
    the form two tags are compared in, so `#Work` in a note's frontmatter
    matches `#work`. `lower`, not `casefold`, to agree with the search
    box's `toLowerCase` (`casefold` turns `Straße` into `strasse`)."""
    tag = tag.strip()
    if tag.startswith("#"):
        tag = tag[1:].strip()
    return tag.strip("/").lower()


def tags_match(note_tag: str, query_tag: str) -> bool:
    """Whether a note's tag satisfies a tag from the query: the same tag,
    or one nested under it. Both sides are normalised here."""
    note_tag = normalize_tag(note_tag)
    query_tag = normalize_tag(query_tag)
    return note_tag == query_tag or note_tag.startswith(query_tag + "/")


@dataclass(frozen=True)
class QueryTerm:
    """Words that stand together, or, with `starts`, one word and every longer
    word it starts."""

    text: str
    starts: bool = False

    def __str__(self) -> str:
        # Quoted, so a word like OR, AND or NOT is a plain word, not an FTS5
        # operator.
        return f'"{self.text}"{"*" if self.starts else ""}'


def fts_query(text: str, *, match_all: bool = False) -> str:
    """The FTS5 query for the text of a parsed query, empty when it has no words."""
    return fts_match(query_terms(text, match_all=match_all), match_all=match_all)


def fts_match(terms: list[list[QueryTerm]], *, match_all: bool) -> str:
    """`query_terms` as FTS5 takes them."""
    groups = [
        f"({' OR '.join(map(str, group))})" if len(group) > 1 else str(group[0])
        for group in terms
    ]
    return (" AND " if match_all else " OR ").join(groups)


def query_terms(text: str, *, match_all: bool = False) -> list[list[QueryTerm]]:
    """What to look for, for the text of a parsed query: a note matches with
    a term of any of the groups, or with `match_all` of each of
    them. A word also matches longer words it starts. Words in quotes must
    stand together, in that order.

    An id such as `ABC-123` is two words to the index, so the any-word query
    also has it as a phrase, with weight: the notes that hold the id outrank
    those with `123` somewhere. Its parts stay, for a note that spells it another way.

    `bm25` can't tell `cat` from the "category" it also matches, so some words
    are in the query a second time without their longer ones (`_very_words`).
    """
    text = _UNUSABLE.sub(" ", text)
    phrases: list[str] = []

    def take(match: re.Match[str]) -> str:
        phrases.append(match.group(1))
        return " "

    rest = _QUOTED.sub(take, text)
    if not match_all:
        phrases += [token for token in ids_in(rest) for _ in range(ID_WEIGHT)]
    words = re.findall(r"\w+", rest)
    very = _very_words(words, ids_in(rest))
    terms = [_forms(word, word in very) for word in words]
    terms += [[QueryTerm(phrase)] for phrase in phrases if re.search(r"\w", phrase)]
    return terms


def _has_digit(word: str) -> bool:
    return any(char.isdigit() for char in word)


def _very_words(words: list[str], ids: list[str]) -> set[str]:
    """The words that count more than the longer ones they start: those of a
    short query, and those of letters and digits. Not the parts of an id, which
    would count against the id."""
    parts = set(re.findall(r"\w+", " ".join(ids)))
    few = len(words) <= _FEW_WORDS
    very = [
        word
        for word in dict.fromkeys(words)
        if word not in parts and (few or (_has_digit(word) and not word.isdigit()))
    ]
    return set(very[:_MOST_IDS])


def _forms(word: str, very: bool) -> list[QueryTerm]:
    """The terms for a word, longer words it starts included, and with `very`
    the word itself once more.

    The index has "deploy" as `deploi`, as it writes a last `y`, but
    "deployment" as `deploy`: neither starts with the other. So a word such as
    "deploying" is also looked up with its `y` kept, which `deploye` does (the
    index drops that `e`), and "deployment" also as "deploy"."""
    forms = [QueryTerm(word, starts=True)]
    if form := _KEEPS_Y.fullmatch(word):
        forms.append(QueryTerm(f"{form[1]}e", starts=True))
    elif form := _HAS_Y.fullmatch(word):
        forms.append(QueryTerm(form[1]))
    if very:
        forms.append(QueryTerm(word))
    return forms


def ids_in(text: str) -> list[str]:
    """The different ids in `text`, as they stand there."""
    ids = [
        token
        for token in _JOINED.findall(_UNUSABLE.sub(" ", text))
        if len(token) <= _LONGEST_ID and not token.isalnum() and _has_digit(token)
    ]
    return list(dict.fromkeys(ids))[:_MOST_IDS]


def has_phrase(text: str) -> bool:
    """Whether the text of a parsed query has words in quotes."""
    return any(re.search(r"\w", phrase) for phrase in _QUOTED.findall(text))


def property_key(key: str) -> str:
    """A key as it is searched: lower-cased, spaces as `-`, since a filter is
    one word."""
    return _same_form("-".join(key.split()))


def property_text(text: str) -> str:
    return _same_form(" ".join(text.split()))


def _same_form(text: str) -> str:
    """Lower-cased, and an accent is part of its letter, however it was typed."""
    return unicodedata.normalize("NFC", text.lower())


def as_yaml(text: str) -> str:
    """A value typed in a search, as YAML reads it in a note."""
    if not _YAML_SCALAR.fullmatch(text):
        return text
    try:
        value = yaml.safe_load(text)
        return str(value).lower() if isinstance(value, (bool, int, float)) else text
    except (yaml.YAMLError, ValueError):
        return text


def as_number(text: str) -> float | None:
    if not re.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?", text):
        return None
    number = float(text)
    return number if math.isfinite(number) else None


def as_day(text: str) -> str | None:
    """The day of a date or a time, that of UTC when it has an offset."""
    if not re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        moment = datetime.fromisoformat(text.upper())
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return moment.date().isoformat()


@dataclass(frozen=True)
class PropertyFilter:
    """The notes one of whose values for `key` is `value`, lower-cased, or
    before or after it, a number or a day. `*` is any value."""

    key: str
    operator: str
    value: str
    excluded: bool = False


@dataclass(frozen=True)
class ParsedQuery:
    text: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    filters: tuple[PropertyFilter, ...] = ()

    @property
    def is_listing(self) -> bool:
        """Whether it has no words to rank by and still asks for notes."""
        return not re.search(r"\w", self.text) and (self.has_tags or bool(self.filters))

    @property
    def has_tags(self) -> bool:
        return bool(self.include or self.exclude)

    def matches(self, note_tags: Iterable[str]) -> bool:
        tags = list(note_tags)
        return all(
            any(tags_match(tag, wanted) for tag in tags) for wanted in self.include
        ) and not any(
            tags_match(tag, unwanted) for tag in tags for unwanted in self.exclude
        )


def parse_query(
    query: str, is_key: Callable[[str], bool] = lambda key: False
) -> ParsedQuery:
    """`is_key` says whether a note has a property of that name; without it
    `key:value` stays text. `key:*` is a filter all the same, as it is no text."""
    include: list[str] = []
    exclude: list[str] = []

    def take(match: re.Match[str]) -> str:
        tag = normalize_tag(
            match.group(2) if match.group(2) is not None else match.group(3)
        )
        if tag:
            (exclude if match.group(1) else include).append(tag)
        return " "

    filters: list[PropertyFilter] = []

    untagged = _TAG_TOKEN.sub(take, query)
    quoted_words = [match.span() for match in _QUOTED.finditer(untagged)]

    def take_filter(match: re.Match[str]) -> str:
        minus, key, operator, quoted, plain = match.groups()
        key = property_key(key)
        value = property_text(quoted if quoted is not None else plain)
        in_quotes = any(start < match.start() < end for start, end in quoted_words)
        compares = operator == ":" or (
            as_number(as_yaml(value)) is not None or as_day(value) is not None
        )
        could_be = value and compares and not in_quotes and key not in _TEXT_KEYS
        if (
            not could_be
            or len(filters) == _MOST_FILTERS
            or not (operator == ":" and value == "*" or is_key(key))
        ):
            return match.group(0)
        filters.append(PropertyFilter(key, operator, value, bool(minus)))
        return " "

    text = _PROPERTY_TOKEN.sub(take_filter, untagged)
    return ParsedQuery(
        text=" ".join(text.split()),
        include=tuple(include),
        exclude=tuple(exclude),
        filters=tuple(filters),
    )
