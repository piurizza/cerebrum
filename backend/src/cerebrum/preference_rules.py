"""What a vault's preferences may be, from the environment or the app."""

from __future__ import annotations

import unicodedata

# The longest format of a daily note's heading, and what it can't hold: control
# characters, line breaks and halves of a character.
MAX_DAILY_HEADING = 100
_NOT_IN_A_LINE = ("Cc", "Cs", "Zl", "Zp")


def clean_vault_folder(
    value: str,
    setting: str,
    *,
    example: str = "a plain vault-relative folder like 'daily' or 'journal/daily'",
) -> str:
    """Trim whitespace and leading/trailing slashes; an empty result means
    "use the default". A leading slash would otherwise make every path
    built from the folder absolute. `.` and `..` segments fail startup
    loudly instead of producing paths that every note write then rejects."""
    folder = value.strip().strip("/")
    if not folder:
        return ""
    if any(ord(char) < 32 or ord(char) == 127 for char in folder):
        raise ValueError(f"{setting} can't contain control characters, got {value!r}")
    if any(segment in ("", ".", "..") for segment in folder.split("/")):
        raise ValueError(f"{setting} must be {example}, got {value!r}")
    # Same rule as `notes/wikilinks.py`'s `is_hidden_path`.
    if any(segment.startswith(".") for segment in folder.split("/")):
        raise ValueError(
            f"{setting} can't be inside a hidden folder, got "
            f"{value!r}: notes there are never indexed or listed"
        )
    return folder


def clean_home_note(value: str, setting: str) -> str:
    """A vault-relative note path for the start page, `.md` added when
    missing; empty means no start note. Same path rules as a folder."""
    note = clean_vault_folder(
        value,
        setting,
        example="a plain vault-relative note path like 'index.md' or 'notes/home.md'",
    )
    if note and not note.endswith(".md"):
        note += ".md"
    return note


def clean_daily_heading(value: str, setting: str) -> str:
    """The date format of a new daily note's heading (`notes/date_format.py`),
    trimmed; empty means the full date."""
    heading = value.strip()
    if any(unicodedata.category(char) in _NOT_IN_A_LINE for char in heading):
        raise ValueError(f"{setting} must be one line of text, got {value!r}")
    if len(heading) > MAX_DAILY_HEADING:
        raise ValueError(
            f"{setting} can be at most {MAX_DAILY_HEADING} characters long"
        )
    return heading
