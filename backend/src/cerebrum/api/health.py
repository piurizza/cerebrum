from __future__ import annotations

from fastapi import APIRouter, Response

from cerebrum.settings import get_settings

router = APIRouter()


@router.get("/health")
def health_check(response: Response) -> dict[str, str]:
    """`degraded` when any served vault's folder is missing, but 503 only
    when it's the main vault's. Compose starts the frontend once this
    answers 2xx and the desktop app refuses anything else, so a missing
    extra vault must not take every vault offline; `GET /api/vaults` says
    which one. Unsigned callers reach this, so it never names a vault
    (KTD11); the startup log does."""
    settings = get_settings()
    main, *extras = settings.vault_configs()
    main_ok = main.root.exists()
    vaults_ok = main_ok and all(config.root.exists() for config in extras)
    if not main_ok:
        response.status_code = 503
    return {
        "status": "ok" if vaults_ok else "degraded",
        "app_name": settings.app_name,
    }
