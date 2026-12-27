"""Which notes a listing or a search is limited to."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from cerebrum.index.search_query import PropertyFilter, as_day, as_number, as_yaml


@dataclass(frozen=True)
class NoteScope:
    """The notes of `folder`, subfolders included (all of them without one),
    whose file is dated `changed_since` or later; a time without an offset
    counts as UTC. A note whose last indexing failed is stored with a
    negative date and counts as changed, since what is known of it is old. Of
    these, the ones every one of `filters` keeps. A query takes `keys` for
    filters also where no note has them."""

    folder: str = ""
    changed_since: datetime | None = None
    filters: tuple[PropertyFilter, ...] = ()
    keys: frozenset[str] = frozenset()

    def where(self, *, few: bool = False) -> tuple[str, dict[str, object]]:
        """An SQL condition on `notes`, whose other tables in the statement
        have no `path` or `mtime`, and its named parameters. With `few`, for a
        statement that looks at few notes: it asks for the properties of each,
        rather than first for every note that has the wanted one."""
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
        for number, wanted in enumerate(self.filters):
            name = f"property_{number}"
            condition, values = _condition(wanted, name)
            has = "EXISTS (SELECT 1" if few else "path IN (SELECT source_path"
            of_note = "source_path = path AND " if few else ""
            clauses.append(
                f"{'NOT ' if wanted.excluded else ''}{has} FROM properties"
                f" WHERE {of_note}key = :{name}_key AND {condition})"
            )
            params |= {f"{name}_key": wanted.key, **values}
        return " AND ".join(clauses), params

    def narrowed(self, filters: tuple[PropertyFilter, ...]) -> NoteScope:
        return replace(self, filters=self.filters + filters)

    @property
    def is_everything(self) -> bool:
        return self.where()[0] == "1"


def _condition(wanted: PropertyFilter, name: str) -> tuple[str, dict[str, object]]:
    """An SQL condition on a row of `properties`, and its parameters."""
    as_read = as_yaml(wanted.value)
    number, day = as_number(as_read), as_day(wanted.value)
    if wanted.operator != ":":
        column, value = ("number", number) if day is None else ("day", day)
        return f"{column} {wanted.operator} :{name}", {name: value}
    if wanted.value == "*":
        return "1", {}
    return (
        f"(text IN (:{name}, :{name}_read) OR number = :{name}_number"
        f" OR day = :{name}_day)",
        {
            name: wanted.value,
            f"{name}_read": as_read,
            f"{name}_number": number,
            f"{name}_day": day,
        },
    )


EVERY_NOTE = NoteScope()
