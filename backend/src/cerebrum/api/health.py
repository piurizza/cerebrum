from __future__ import annotations

from fastapi import APIRouter, Response

from cerebrum.settings import get_settings

router = APIRouter()


@router.get("/health")
def health_check(response: Response) -> dict[str, str]:
    """Degraded (503) when any served vault's folder is missing. Unsigned
    callers reach this, so it never says which vault (KTD11); the startup
    log names it."""
    settings = get_settings()
    vaults_ok = all(config.root.exists() for config in settings.vault_configs())
    if not vaults_ok:
        response.status_code = 503
    return {
        "status": "ok" if vaults_ok else "degraded",
        "app_name": settings.app_name,
    }
