from fastapi import APIRouter, Depends

from goosebit.auth.api_keys import authenticate_api_key

from . import v1

router = APIRouter(prefix="/api", dependencies=[Depends(authenticate_api_key)])
router.include_router(v1.router)  # type: ignore[attr-defined]
