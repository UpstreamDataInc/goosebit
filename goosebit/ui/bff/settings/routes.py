from fastapi import APIRouter

from goosebit.api.v1.settings import routes
from goosebit.api.v1.settings.users.routes import read_access

from . import api_keys, users

router = APIRouter(prefix="/settings")

router.include_router(users.router)  # type: ignore[attr-defined]
router.include_router(api_keys.router)  # type: ignore[attr-defined]

router.add_api_route(
    "/permissions",
    routes.settings_permissions_get,
    methods=["GET"],
    dependencies=[read_access],
    name="bff_settings_permissions_get",
    response_model_exclude_none=True,
)
