"""How the server is doing, for whoever runs it: `GET /api/status` for an
admin, and `/metrics` for a monitoring system, which the bundled proxy doesn't
forward. `/api/health` stays the open yes or no."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from cerebrum.api.deps import require_admin
from cerebrum.api.version import VersionInfo, get_version
from cerebrum.duties import embeddings_are_down
from cerebrum.history.recorder import has_failed, history_of
from cerebrum.index.index_file import IndexFile
from cerebrum.notes.file_lock import is_flagged
from cerebrum.search import embeddings
from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime, VaultStatus

router = APIRouter()
# Mounted without `/api` (`main.py`), where the bundled proxy sends nothing.
metrics_router = APIRouter()

_STARTED = datetime.now(UTC)


HistoryStatus = Literal["off", "on", "failed"]


class MeaningStatus(BaseModel):
    """How far search by meaning is in one vault."""

    # Notes whose vector fits their text and the model in use.
    embedded: int
    # Notes the model could not take; tried again when they change.
    failed: int


class VaultHealth(BaseModel):
    name: str
    status: VaultStatus
    # What is wrong with a vault that is `unavailable`.
    reason: str | None
    notes: int
    # Files that need repair (`GET /api/note-problems` lists them).
    note_problems: int
    # Whether changes made outside Cerebrum are seen at once; otherwise at
    # the next rescan, or after a restart with the watcher turned off.
    watching: bool
    # Null while search by meaning is off.
    meaning: MeaningStatus | None
    # `failed` when it is on but could not be opened, or the last version could
    # not be written.
    history: HistoryStatus


class ServerStatus(VersionInfo):
    # `degraded` when a vault can't be served or keeps no history though it
    # should, or the embeddings endpoint doesn't answer.
    status: Literal["ok", "degraded"]
    started_at: datetime
    # The embeddings endpoint: `down` from its last failure until it answers.
    embeddings: Literal["off", "ok", "down"]
    vaults: list[VaultHealth]


def _count(index: IndexFile, sql: str, values: tuple[str, ...] = ()) -> int:
    with index.reading() as conn:
        return int(conn.execute(sql, values).fetchone()[0])


def _meaning(index: IndexFile) -> MeaningStatus | None:
    if not embeddings.configured():
        return None
    # The id has the dimension only once the endpoint has answered.
    model = get_settings().cerebrum_embeddings_model
    fits = (
        "SELECT COUNT(*) FROM note_vectors v JOIN notes n ON n.path = v.path"
        " AND n.content_hash = v.content_hash"
        " WHERE (v.model = ? OR substr(v.model, 1, length(?) + 1) = ? || '/')"
        " AND v.vector IS "
    )
    return MeaningStatus(
        embedded=_count(index, f"{fits} NOT NULL", (model,) * 3),
        failed=_count(index, f"{fits} NULL", (model,) * 3),
    )


def _history(runtime: VaultRuntime) -> HistoryStatus:
    history = history_of(runtime.config.root)
    if history is None:
        return "failed" if has_failed(runtime.config.root) else "off"
    return "failed" if history.is_failing else "on"


def _health_of(runtime: VaultRuntime) -> VaultHealth:
    """Read from the vault's index as a request would, so an index that can't
    be read shows here."""
    health = VaultHealth(
        name=runtime.config.name,
        status=runtime.status,
        reason=runtime.unavailable_reason,
        notes=0,
        note_problems=0,
        watching=is_flagged(runtime.watched_flag),
        meaning=None,
        history=_history(runtime),
    )
    try:
        health.notes = _count(runtime.index, "SELECT COUNT(*) FROM notes")
        health.note_problems = _count(
            runtime.index, "SELECT COUNT(*) FROM note_problems"
        )
        health.meaning = _meaning(runtime.index)
    except sqlite3.Error as exc:
        health.status = "unavailable"
        health.reason = f"its index can't be read: {exc}"
    return health


def server_status(vaults: dict[str, VaultRuntime]) -> ServerStatus:
    each = [_health_of(one) for one in vaults.values() if not one.removed]
    model: Literal["off", "ok", "down"] = "off"
    if embeddings.configured():
        model = "down" if embeddings_are_down() else "ok"
    degraded = model == "down" or any(
        one.status == "unavailable" or one.history == "failed" for one in each
    )
    return ServerStatus(
        **get_version().model_dump(),
        status="degraded" if degraded else "ok",
        started_at=_STARTED,
        embeddings=model,
        vaults=each,
    )


@router.get(
    "/status", response_model=ServerStatus, dependencies=[Depends(require_admin)]
)
def get_status(request: Request) -> ServerStatus:
    return server_status(request.app.state.vaults)


def _escaped(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def metrics_text(status: ServerStatus) -> str:
    """In the Prometheus text format."""
    per_vault: list[tuple[str, str, dict[str, int]]] = [
        (
            "vault_up",
            "Whether the vault can be served.",
            {one.name: int(one.status != "unavailable") for one in status.vaults},
        ),
        (
            "vault_indexing",
            "Whether the vault's first index build is running.",
            {one.name: int(one.status == "indexing") for one in status.vaults},
        ),
        (
            "vault_watching",
            "Whether changes made outside Cerebrum are seen at once.",
            {one.name: int(one.watching) for one in status.vaults},
        ),
        (
            "notes",
            "Notes in the index.",
            {one.name: one.notes for one in status.vaults},
        ),
        (
            "note_problems",
            "Files that need repair.",
            {one.name: one.note_problems for one in status.vaults},
        ),
        (
            "notes_embedded",
            "Notes that search by meaning can find.",
            {
                one.name: one.meaning.embedded
                for one in status.vaults
                if one.meaning is not None
            },
        ),
        (
            "notes_embedding_failed",
            "Notes the embeddings model could not take.",
            {
                one.name: one.meaning.failed
                for one in status.vaults
                if one.meaning is not None
            },
        ),
        (
            "history_up",
            "Whether versions of the vault's notes are kept.",
            {
                one.name: int(one.history != "failed")
                for one in status.vaults
                if one.history != "off"
            },
        ),
    ]
    lines = [
        "# HELP cerebrum_info The running version.",
        "# TYPE cerebrum_info gauge",
        f'cerebrum_info{{version="{_escaped(status.version)}",'
        f'commit="{_escaped(status.commit or "")}"}} 1',
        "# HELP cerebrum_start_time_seconds When the server started.",
        "# TYPE cerebrum_start_time_seconds gauge",
        f"cerebrum_start_time_seconds {status.started_at.timestamp():.0f}",
    ]
    if status.embeddings != "off":
        lines += [
            "# HELP cerebrum_embeddings_up Whether the embeddings endpoint answers.",
            "# TYPE cerebrum_embeddings_up gauge",
            f"cerebrum_embeddings_up {int(status.embeddings == 'ok')}",
        ]
    for name, told, values in per_vault:
        if values:
            lines += [f"# HELP cerebrum_{name} {told}", f"# TYPE cerebrum_{name} gauge"]
            lines += [
                f'cerebrum_{name}{{vault="{_escaped(vault)}"}} {value}'
                for vault, value in values.items()
            ]
    return "\n".join(lines) + "\n"


@metrics_router.get("/metrics", include_in_schema=False)
def get_metrics(request: Request) -> Response:
    """Without a sign-in, so only where it was asked for (`CEREBRUM_METRICS`),
    and for whoever reaches the backend itself."""
    if not get_settings().cerebrum_metrics:
        raise HTTPException(status_code=404, detail="Not Found")
    return Response(
        metrics_text(server_status(request.app.state.vaults)),
        media_type="text/plain; version=0.0.4",
    )
