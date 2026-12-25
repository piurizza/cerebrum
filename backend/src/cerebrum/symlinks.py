from __future__ import annotations

import errno
import sys
from pathlib import Path


def resolve_links(path: Path) -> Path | None:
    """`path.resolve()`, or None when its links lead in a circle. Python 3.12
    raises a `RuntimeError` for that; later versions give the path back as it
    is, to fail only when it is read."""
    try:
        resolved = path.resolve()
        # Python 3.12 stops at the loop in `loop/../link.md` and leaves `link.md`
        # unfollowed, though it may lead out of the vault.
        if sys.version_info < (3, 13) and resolved.resolve() != resolved:
            return None
    except (OSError, RuntimeError):
        return None
    try:
        resolved.stat()
    except OSError as exc:
        # Anything else, such as a file that isn't there, is for the caller.
        if exc.errno == errno.ELOOP:
            return None
    return resolved
