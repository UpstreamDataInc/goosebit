from fastapi import APIRouter, Depends

from goosebit.auth import validate_current_user
from goosebit.auth.api_keys import authenticate_api_key

from . import telemetry, v1

router = APIRouter(prefix="/api", dependencies=[Depends(authenticate_api_key), Depends(validate_current_user)])
router.include_router(telemetry.router)  # type: ignore[attr-defined]
router.include_router(v1.router)  # type: ignore[attr-defined]
