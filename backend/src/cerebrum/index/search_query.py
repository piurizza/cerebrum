"""The search query language shared by `GET /api/search`, the MCP
`search-notes` tool and the sidebar search box
(frontend/src/lib/tagQuery.ts): `#tag` keeps notes carrying that tag (or a
tag nested under it, `#work` -> `work/clientA`), `-#tag` drops them, and
`#"two words"` quotes a tag with a space. Everything else is left as text
for the full-text search, which `fts_query` writes. Both sides run the cases in
fixtures/tag-query.json, so they can't drift apart."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# A tag starts the query or follows whitespace, so `pre#fix` stays a word,
# and needs something besides digits, so `issue #42` stays words (as in
# Obsidian). An unterminated quote runs to the end of the query.
_TAG_TOKEN = re.compile(r'(?<!\S)(-?)#(?:"([^"]*)"?|([^\s"]*[^\s"\d][^\s"]*))')
# Words in quotes, of any language's kind. The quotes must stand outside a
# word: those of `6" and 8" pipes` are inch marks.
_QUOTED = re.compile(r'(?<!\w)["“”„«»]([^"“”„«»]*)["“”„«»](?!\w)')
# Letters and digits joined as in `ABC-123` or `v0.8.0`, or marked as in `!245`.
_JOINED = re.compile(r"(?<!\w)[#!]?[^\W_]+(?:[-_#!./]+[^\W_]+)*")
# How many times an id counts, as `bm25` adds up a repeated term. Once was not
# enough: a long note that holds `v0.8.0` ranked below a short one titled
# "Room 8".
ID_WEIGHT = 10
# Longer ones are not ids, and a query holds no more than so many: looking up a
# phrase of thousands of words that every note has keeps the index busy for
# seconds.
_LONGEST_ID = 64
_MOST_IDS = 20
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


def fts_query(text: str, *, match_all: bool = False) -> str:
    """The FTS5 query for the text of a parsed query, empty when it has no
    words: a note matches with any of the terms, or with `match_all` all of
    them. A word also matches longer words it starts. Words in quotes must
    stand together, in that order.

    An id such as `ABC-123` is two words to the index, so the any-word query
    also has it as a phrase, with weight: the notes that hold the id outrank
    those with `123` somewhere. Its parts stay, for a note that spells it another way.
    """
    text = _UNUSABLE.sub(" ", text)
    phrases: list[str] = []

    def take(match: re.Match[str]) -> str:
        phrases.append(match.group(1))
        return " "

    rest = _QUOTED.sub(take, text)
    if not match_all:
        phrases += [token for token in ids_in(rest) for _ in range(ID_WEIGHT)]
    # Each term is quoted so a word like OR, AND or NOT is a plain word, not
    # an FTS5 operator.
    terms = [f'"{word}"*' for word in re.findall(r"\w+", rest)]
    terms += [f'"{phrase}"' for phrase in phrases if re.search(r"\w", phrase)]
    return (" AND " if match_all else " OR ").join(terms)


def ids_in(text: str) -> list[str]:
    """The different ids in `text`, as they stand there."""
    ids = [
        token
        for token in _JOINED.findall(_UNUSABLE.sub(" ", text))
        if len(token) <= _LONGEST_ID
        and not token.isalnum()
        and any(char.isdigit() for char in token)
    ]
    return list(dict.fromkeys(ids))[:_MOST_IDS]


def has_phrase(text: str) -> bool:
    """Whether the text of a parsed query has words in quotes."""
    return any(re.search(r"\w", phrase) for phrase in _QUOTED.findall(text))


@dataclass(frozen=True)
class ParsedQuery:
    text: str
    include: tuple[str, ...]
    exclude: tuple[str, ...]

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


def parse_query(query: str) -> ParsedQuery:
    include: list[str] = []
    exclude: list[str] = []

    def take(match: re.Match[str]) -> str:
        tag = normalize_tag(
            match.group(2) if match.group(2) is not None else match.group(3)
        )
        if tag:
            (exclude if match.group(1) else include).append(tag)
        return " "

    text = " ".join(_TAG_TOKEN.sub(take, query).split())
    return ParsedQuery(text=text, include=tuple(include), exclude=tuple(exclude))
