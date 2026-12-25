"""Which Cerebrum is running, for a signed-in caller. Not on the open
`/api/health`: a stranger is not told what they face."""

from __future__ import annotations

import os

from fastapi import APIRouter
from pydantic import BaseModel

from cerebrum import __version__

router = APIRouter()


class VersionInfo(BaseModel):
    version: str
    # The git commit the image was built from, set by the release workflow
    # (`backend/Dockerfile`); null for a build made any other way.
    commit: str | None


@router.get("/version", response_model=VersionInfo)
def get_version() -> VersionInfo:
    return VersionInfo(
        version=__version__, commit=os.environ.get("CEREBRUM_BUILD_COMMIT") or None
    )
