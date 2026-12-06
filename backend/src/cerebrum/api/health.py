from __future__ import annotations

from fastapi import APIRouter, Request, Response

from cerebrum.settings import get_settings
from cerebrum.vaults import VaultRuntime

router = APIRouter()


@router.get("/health")
def health_check(request: Request, response: Response) -> dict[str, str]:
    """`degraded` when any served vault is not `ok` -- its folder is
    missing or not a folder, or it failed to start -- but 503 only when
    it's the main vault. Compose starts the frontend once this answers 2xx
    and the desktop app refuses anything else, so a missing extra vault
    must not take every vault offline; `GET /api/vaults` says which one.
    Unsigned callers reach this, so it never names a vault (KTD11); the
    startup log does."""
    vaults: dict[str, VaultRuntime] = request.app.state.vaults
    main = vaults[request.app.state.default_vault]
    vaults_ok = all(runtime.ok for runtime in vaults.values())
    if not main.ok:
        response.status_code = 503
    return {
        "status": "ok" if vaults_ok else "degraded",
        "app_name": get_settings().app_name,
    }
