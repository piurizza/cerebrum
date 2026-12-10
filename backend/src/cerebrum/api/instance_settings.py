from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from cerebrum.api.deps import require_admin
from cerebrum.settings import AccessLevel, get_settings

router = APIRouter()


class InstanceSettings(BaseModel):
    """The effective values of the instance-wide switches (KTD8). They are
    environment settings: Settings shows them read-only, with the variable
    to change. Each setting added later adds its field here."""

    # `CEREBRUM_MAIN_VAULT_ACCESS`: what an account without a rule on the
    # main vault may do there.
    main_vault_access: AccessLevel
    # `CEREBRUM_ACTIVITY_LOG` and `CEREBRUM_ACTIVITY_RETENTION_DAYS`:
    # whether changes and admin actions are recorded, and how many days
    # an entry is kept (`None`: forever).
    activity_log: bool
    activity_retention_days: int | None
    # `CEREBRUM_VAULTS_DIR` ("" when blank) and whether, in a container, it
    # is on the container's own filesystem, so vaults made there would be
    # lost with the container (`vault_registry.py`).
    vaults_dir: str
    vaults_dir_not_mounted: bool


@router.get("/instance-settings", response_model=InstanceSettings)
def get_instance_settings(
    request: Request, _identity: str = Depends(require_admin)
) -> InstanceSettings:
    settings = get_settings()
    return InstanceSettings(
        main_vault_access=settings.cerebrum_main_vault_access,
        activity_log=settings.cerebrum_activity_log,
        activity_retention_days=settings.cerebrum_activity_retention_days,
        vaults_dir=str(settings.cerebrum_vaults_dir or ""),
        vaults_dir_not_mounted=bool(
            getattr(request.app.state, "vaults_dir_not_mounted", False)
        ),
    )
