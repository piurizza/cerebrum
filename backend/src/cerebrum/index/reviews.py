"""The notes someone should read again: those that say when, and those nobody
has touched for a long time.

A note asks for it with `reviewed: 2026-12-01`, and is due the vault's review
period after that day, or with `review_by: 2027-01-15`. Marking it reviewed
sets `reviewed`, which counts from then on, also over an older `review_by`."""

from __future__ import annotations

import json
from datetime import date

from pydantic import BaseModel

from cerebrum.index.index_file import IndexFile, read_rows

_DATES = """
    WITH dates AS (
        SELECT source_path,
               MIN(CASE key WHEN 'review_by' THEN day END) AS review_by,
               MAX(CASE key WHEN 'reviewed' THEN day END) AS reviewed,
               MAX(CASE key WHEN 'updated' THEN day END) AS updated,
               MAX(key = 'superseded_by') AS is_replaced
        FROM properties
        WHERE key IN ('review_by', 'reviewed', 'updated', 'superseded_by')
        GROUP BY source_path
    )
"""
_DUE = f"""{_DATES}
    SELECT path, title, day, COUNT(*) OVER () AS total FROM (
        SELECT n.path, n.title,
               CASE WHEN review_by IS NOT NULL
                         AND (reviewed IS NULL OR reviewed < review_by)
                    THEN review_by
                    ELSE date(reviewed, :period) END AS day
        FROM dates JOIN notes AS n ON n.path = source_path
        WHERE NOT is_replaced
    )
    WHERE day <= :today
    ORDER BY day, path LIMIT :limit
"""
# A negative `mtime` marks a note whose last indexing failed.
_STALE = f"""{_DATES}
    SELECT path, title, day, COUNT(*) OVER () AS total FROM (
        SELECT n.path, n.title,
               COALESCE(dates.updated, date(n.mtime, 'unixepoch')) AS day
        FROM notes AS n LEFT JOIN dates ON source_path = n.path
        WHERE n.mtime >= 0 AND review_by IS NULL AND reviewed IS NULL
          AND NOT COALESCE(is_replaced, 0)
          AND NOT EXISTS (
              SELECT 1 FROM json_each(:skipped)
              WHERE substr(n.path, 1, length(value)) = value
          )
    )
    WHERE day <= :before
    ORDER BY day, path LIMIT :limit
"""


# The same days for a few notes: when each is due, by `review_by`, a period after
# `reviewed`, or, without either, a period after its last change.
_OVERDUE = """
    WITH dates AS (
        SELECT n.path, n.mtime,
               MIN(CASE p.key WHEN 'review_by' THEN p.day END) AS review_by,
               MAX(CASE p.key WHEN 'reviewed' THEN p.day END) AS reviewed,
               MAX(CASE p.key WHEN 'updated' THEN p.day END) AS updated,
               COALESCE(MAX(p.key = 'superseded_by'), 0) AS is_replaced
        FROM notes AS n LEFT JOIN properties AS p ON p.source_path = n.path
        WHERE n.path IN (SELECT value FROM json_each(:paths))
        GROUP BY n.path
    )
    SELECT path, day FROM (
        SELECT path, CASE
            WHEN review_by IS NOT NULL AND (reviewed IS NULL OR reviewed < review_by)
                THEN review_by
            WHEN reviewed IS NOT NULL THEN date(reviewed, :period)
            WHEN review_by IS NULL AND mtime >= 0 AND NOT EXISTS (
                    SELECT 1 FROM json_each(:skipped)
                    WHERE substr(dates.path, 1, length(value)) = value
                )
                THEN date(COALESCE(updated, date(mtime, 'unixepoch')), :period)
            END AS day
        FROM dates WHERE NOT is_replaced
    )
    WHERE day <= :today
"""


class ReviewNote(BaseModel):
    path: str
    title: str
    # When it was due, or last changed.
    day: date


class ReviewList(BaseModel):
    """`notes` holds at most the number asked for; `total` counts all."""

    total: int
    notes: list[ReviewNote]


def due_notes(
    index: IndexFile, today: date, period_days: int | None, limit: int
) -> ReviewList:
    """The notes due for a review by `today`, the longest due first. Without a
    period, only those with a `review_by`."""
    return _listed(
        index,
        _DUE,
        {
            "today": today.isoformat(),
            "period": _period(period_days),
            "limit": limit,
        },
    )


def stale_notes(
    index: IndexFile,
    before: date,
    limit: int,
    *,
    skipped_folders: tuple[str, ...],
) -> ReviewList:
    """The notes last changed on `before` or earlier, the oldest first, that say
    nothing about a review. Not those in `skipped_folders`."""
    return _listed(
        index,
        _STALE,
        {
            "before": before.isoformat(),
            "skipped": _folders(skipped_folders),
            "limit": limit,
        },
    )


def overdue_among(
    index: IndexFile,
    paths: list[str],
    today: date,
    period_days: int | None,
    *,
    skipped_folders: tuple[str, ...],
) -> dict[str, date]:
    """Those of `paths` that `due_notes` or `stale_notes` would list, and the day
    each was due."""
    with index.reading() as conn:
        rows = read_rows(
            conn,
            _OVERDUE,
            {
                "paths": json.dumps(paths),
                "today": today.isoformat(),
                "period": _period(period_days),
                "skipped": _folders(skipped_folders),
            },
        )
    return {row["path"]: date.fromisoformat(row["day"]) for row in rows}


def _period(days: int | None) -> str | None:
    return None if days is None else f"+{days} days"


def _folders(folders: tuple[str, ...]) -> str:
    named = [folder.strip("/") + "/" for folder in folders]
    return json.dumps([folder for folder in named if folder != "/"])


def _listed(index: IndexFile, query: str, params: dict[str, object]) -> ReviewList:
    with index.reading() as conn:
        rows = read_rows(conn, query, params)
    return ReviewList(
        total=rows[0]["total"] if rows else 0,
        notes=[
            ReviewNote(path=row["path"], title=row["title"], day=row["day"])
            for row in rows
        ],
    )
