from __future__ import annotations

from fastapi import APIRouter, Depends

from goosebit.auth import validate_current_user

from . import audit, devices, download, rollouts, settings, software

router = APIRouter(prefix="/bff", tags=["bff"], dependencies=[Depends(validate_current_user)])
router.include_router(devices.router)  # type: ignore[attr-defined]
router.include_router(software.router)  # type: ignore[attr-defined]
router.include_router(rollouts.router)  # type: ignore[attr-defined]
router.include_router(audit.router)  # type: ignore[attr-defined]
router.include_router(download.router)  # type: ignore[attr-defined]
router.include_router(settings.router)  # type: ignore[attr-defined]
