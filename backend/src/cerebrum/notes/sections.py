"""The parts of a note under its headings, so that an agent can read one of them
instead of a long note."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from cerebrum.notes.code_regions import fence_states
from cerebrum.notes.frontmatter_block import first_body_line
from cerebrum.notes.parser import heading_text

# Between a heading and the ones above it, in a section's name.
SEPARATOR = " > "
# Around each word that a search matched in a text given to `best_section`.
MATCH_START, MATCH_END = "\x02", "\x03"

# The lines that can begin a section or say whether one does: a heading, or the
# mark of a code block. All that `fence_states` has to see.
_CANDIDATE_LINE = re.compile(
    r"^(?:[ \t]*(?:`{3,}|~{3,})| {0,3}#{1,6}(?=[ \t\r\n]|\Z)).*$", re.MULTILINE
)
_MATCHED_WORD = re.compile(f"{MATCH_START}([^{MATCH_END}]*){MATCH_END}")
# A section is named with all of the one above it when that is no longer than
# this: the text around an answer helps, and costs little.
_ROOMY_CHARS = 2_500
# A section longer than this, about 4,000 tokens, is read in parts if it has any.
LONG_SECTION_CHARS = 16_000
_HEADING_MARK = re.compile(r"^#{1,6}[ \t]+")
# Words that begin the same count as one: `restore` and `restored`.
_WORD_START = 5


@dataclass(frozen=True)
class Section:
    # The headings above this one, from the top, and its own.
    path: tuple[str, ...]
    level: int
    start: int
    # Where the next heading of any level is.
    own_end: int
    # Where the next heading of this level, or of one above, is.
    end: int


class NoSuchSectionError(Exception):
    """No part of the note has this name, and `names` are those of all, or
    several that differ do (`matched`), and `names` are theirs."""

    def __init__(self, names: list[str], *, matched: bool) -> None:
        super().__init__()
        self.names = names
        self.matched = matched


def sections_of(text: str, start: int = 0) -> list[Section]:
    """The sections of `text` from `start` on, in order. Not the text above the
    first heading. A heading in a code block is none."""
    lines = list(_CANDIDATE_LINE.finditer(text, start))
    fenced = fence_states(line[0] for line in lines)
    heads = [
        (line.start(), line[0].split()[0].count("#"), heading_text(line[0]) or "")
        for line, in_code in zip(lines, fenced, strict=True)
        if not in_code
    ]
    sections = []
    # The sections that the one being read is in, by their number in `heads`.
    around: list[int] = []
    ends = [len(text)] * len(heads)
    paths: list[tuple[str, ...]] = []
    for number, (at, level, heading) in enumerate(heads):
        while around and heads[around[-1]][1] >= level:
            ends[around.pop()] = at
        around.append(number)
        paths.append((*(heads[one][2] for one in around[:-1]), heading))
    for number, (at, level, _) in enumerate(heads):
        own_end = heads[number + 1][0] if number + 1 < len(heads) else len(text)
        sections.append(Section(paths[number], level, at, own_end, ends[number]))
    return sections


def _key(name: str) -> str:
    return " ".join(_unmarked(name).casefold().split())


class _Names:
    """What the sections of one note can be called: by all the headings from the
    top, or by the last of them where that means only one. Sections that differ in
    nothing but capitals have the same names."""

    def __init__(self, sections: list[Section]) -> None:
        self._sections = sections
        self._keys = [_key(SEPARATOR.join(one.path)) for one in sections]
        self._whole = set(self._keys)
        self._ending: dict[str, set[str]] = {}
        for one, key in zip(sections, self._keys, strict=True):
            for start in range(1, len(one.path)):
                ending = _key(SEPARATOR.join(one.path[start:]))
                self._ending.setdefault(ending, set()).add(key)

    def _meant(self, name: str) -> set[str]:
        key = _key(name)
        return {key} if key in self._whole else self._ending.get(key, set())

    def of(self, section: Section) -> str:
        """The shortest name that means `section`."""
        whole = SEPARATOR.join(section.path)
        for start in range(len(section.path) - 1, 0, -1):
            name = SEPARATOR.join(section.path[start:])
            if self._meant(name) == {_key(whole)}:
                return name
        return whole

    def of_all(self, sections: list[Section]) -> list[str]:
        return list(dict.fromkeys(name for one in sections if (name := self.of(one))))

    def find(self, name: str) -> list[Section]:
        """The sections that `name` means, also written with its `#`s."""
        meant = self._meant(name) or self._meant(_HEADING_MARK.sub("", name.strip()))
        found = [
            one
            for one, key in zip(self._sections, self._keys, strict=True)
            if key in meant
        ]
        if len(meant) != 1:
            names = self.of_all(found or self._sections)
            raise NoSuchSectionError(names, matched=bool(found))
        return found


def read_section(content: str, name: str) -> tuple[str, list[str]]:
    """The section `name` of a note's whole text, as a heading, or as
    `Above > Heading` where several differ only in what they are under. Of a long
    one with sections of its own, only what stands above these, and their names.
    Where nothing tells two apart, both. Raises NoSuchSectionError."""
    lines = content.split("\n")[: first_body_line(content) - 1]
    sections = sections_of(content, sum(len(line) + 1 for line in lines))
    names = _Names(sections)
    parts = []
    inner: list[Section] = []
    for one in names.find(name):
        cut = one.end - one.start > LONG_SECTION_CHARS and one.own_end < one.end
        parts.append(content[one.start : one.own_end if cut else one.end].rstrip())
        if cut:
            inner += [
                below
                for below in sections
                if one.start < below.start < one.end and below.path[:-1] == one.path
            ]
    return "\n\n".join(parts), names.of_all(inner)


def best_section(marked: str) -> str | None:
    """The name of the section of a note's body where the words of a search are,
    each marked with `MATCH_START` and `MATCH_END`. None when that is no smaller
    than the note, or when the words are above the first heading."""
    sections = [
        Section(
            tuple(_unmarked(name) for name in one.path),
            one.level,
            one.start,
            one.own_end,
            one.end,
        )
        for one in sections_of(marked)
    ]
    if not sections:
        return None
    words = [_words(marked[one.start : one.own_end]) for one in sections]
    above_all = _words(marked[: sections[0].start])
    within = Counter(word for some in (*words, above_all) for word in some)

    def score(some: set[str]) -> float:
        # A word that few sections have says more than one that most have.
        return sum(math.log(1 + len(sections) / within[word]) for word in some)

    scores = [score(some) for some in words]
    if max(scores) <= 0 or score(above_all) > max(scores):
        return None
    best = sections[scores.index(max(scores))]
    for above in reversed(sections[: sections.index(best)]):
        if above.end >= best.end and above.end - above.start <= _ROOMY_CHARS:
            best = above
    if best.start == sections[0].start and best.end == len(marked):
        return None
    return _Names(sections).of(best)


def _unmarked(text: str) -> str:
    return text.replace(MATCH_START, "").replace(MATCH_END, "")


def _words(text: str) -> set[str]:
    return {word.casefold()[:_WORD_START] for word in _MATCHED_WORD.findall(text)}
