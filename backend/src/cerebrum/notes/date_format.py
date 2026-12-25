"""A date written the way a format says, such as `dddd, D MMMM YYYY`.

The web app formats dates with the same rules (`lib/dateFormat.ts`), with
names in the browser's language where these are English; both are checked
against `fixtures/date-format.json`."""

from __future__ import annotations

import re
from datetime import datetime

# Longest first: `MMMM` must not be read as two `MM`.
_TOKENS = "YYYY|YY|MMMM|MMM|MM|M|DD|D|dddd|ddd|HH|mm"
_TOKEN = re.compile(_TOKENS)
# Text in square brackets, or a run of letters.
_PART = re.compile(r"\[([^\]\[]*)\]|[^\W\d_]+")


def format_date(date_format: str, when: datetime) -> str:
    """`date_format` with its tokens filled in from `when`. A word made of
    more than tokens is text ("Daily" is not a day and "aily"), and so is
    everything in square brackets, which are dropped."""
    values = {
        "YYYY": f"{when.year:04}",
        "YY": f"{when.year % 100:02}",
        "MMMM": f"{when:%B}",
        "MMM": f"{when:%b}",
        "MM": f"{when.month:02}",
        "M": str(when.month),
        "DD": f"{when.day:02}",
        "D": str(when.day),
        "dddd": f"{when:%A}",
        "ddd": f"{when:%a}",
        "HH": f"{when.hour:02}",
        "mm": f"{when.minute:02}",
    }

    def fill(part: re.Match[str]) -> str:
        if part[1] is not None:
            return part[1]
        if _TOKEN.sub("", part[0]):  # in one go: `(?:…)+` could take forever
            return part[0]
        return _TOKEN.sub(lambda token: values[token[0]], part[0])

    return _PART.sub(fill, date_format)
