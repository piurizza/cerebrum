"""Which notes a listing or a search is limited to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class NoteScope:
    """The notes of `folder`, subfolders included (all of them without one),
    whose file is dated `changed_since` or later; a time without an offset
    counts as UTC. A note whose last indexing failed is stored with a
    negative date and counts as changed, since what is known of it is old."""

    folder: str = ""
    changed_since: datetime | None = None

    def where(self) -> tuple[str, dict[str, object]]:
        """An SQL condition on `notes`, whose other tables in the statement
        have no `path` or `mtime`, and its named parameters."""
        clauses = ["1"]
        params: dict[str, object] = {}
        folder = self.folder.strip().strip("/")
        if folder:
            # A range on the path's own index: `0` is the character after `/`.
            clauses.append("path > :low AND path < :high")
            params |= {"low": f"{folder}/", "high": f"{folder}0"}
        if self.changed_since is not None:
            since = self.changed_since
            if since.tzinfo is None:
                since = since.replace(tzinfo=UTC)
            clauses.append("(mtime >= :since OR mtime < 0)")
            params["since"] = since.timestamp()
        return " AND ".join(clauses), params

    @property
    def is_everything(self) -> bool:
        return self.where()[0] == "1"


EVERY_NOTE = NoteScope()
