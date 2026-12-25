"""The notes someone should read again: those that say when, and those nobody
has touched for a long time.

A note asks for it with `reviewed: 2026-12-01`, and is due the vault's review
period after that day, or with `review_by: 2027-01-15`. Marking it reviewed
sets `reviewed`, which counts from then on, also over an older `review_by`."""

from __future__ import annotations

import json
import sqlite3
from datetime import date

from pydantic import BaseModel

from cerebrum.index.db import write_lock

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
    conn: sqlite3.Connection, today: date, period_days: int | None, limit: int
) -> ReviewList:
    """The notes due for a review by `today`, the longest due first. Without a
    period, only those with a `review_by`."""
    return _listed(
        conn,
        _DUE,
        {
            "today": today.isoformat(),
            "period": None if period_days is None else f"+{period_days} days",
            "limit": limit,
        },
    )


def stale_notes(
    conn: sqlite3.Connection,
    before: date,
    limit: int,
    *,
    skipped_folders: tuple[str, ...],
) -> ReviewList:
    """The notes last changed on `before` or earlier, the oldest first, that say
    nothing about a review. Not those in `skipped_folders`."""
    folders = [folder.strip("/") + "/" for folder in skipped_folders]
    skipped = json.dumps([folder for folder in folders if folder != "/"])
    return _listed(
        conn, _STALE, {"before": before.isoformat(), "skipped": skipped, "limit": limit}
    )


def _listed(
    conn: sqlite3.Connection, query: str, params: dict[str, object]
) -> ReviewList:
    with write_lock:
        rows = conn.execute(query, params).fetchall()
    return ReviewList(
        total=rows[0]["total"] if rows else 0,
        notes=[
            ReviewNote(path=row["path"], title=row["title"], day=row["day"])
            for row in rows
        ],
    )
