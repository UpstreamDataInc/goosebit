from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from tortoise.expressions import Q

from goosebit.api.v1.settings.permissions import Principal, validate_grant
from goosebit.api.v1.settings.users import routes
from goosebit.api.v1.settings.users.requests import (
    UserPatchRequest,
    UserPermissionsPatchRequest,
)
from goosebit.db.models import User
from goosebit.schema.users import UserSchema
from goosebit.ui.bff.common.columns import SettingsUsersColumns
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.ui.bff.common.responses import DTColumns
from goosebit.ui.bff.common.util import parse_datatables_query
from goosebit.ui.bff.settings.users.responses import BFFSettingsUsersResponse

router = APIRouter(prefix="/users")


@router.get(
    "",
    dependencies=[routes.read_access],
)
async def settings_users_get(
    dt_query: Annotated[DataTableRequest, Depends(parse_datatables_query)],
) -> BFFSettingsUsersResponse:
    filters: list[Q] = []

    def search_filter(search_value: str) -> Q:
        base_filter = Q(Q(username__icontains=search_value), join_type="OR")
        return Q(base_filter, *filters, join_type="AND")

    query = User.all()

    return await BFFSettingsUsersResponse.convert(dt_query, query, search_filter)


@router.api_route(
    "",
    methods=["QUERY"],
    dependencies=[routes.read_access],
)
async def settings_users_query(dt_query: DataTableRequest) -> BFFSettingsUsersResponse:
    return await settings_users_get(dt_query)


router.add_api_route(
    "",
    routes.settings_users_put,
    methods=["PUT"],
    dependencies=[routes.write_access],
    name="bff_settings_users_put",
)

router.add_api_route(
    "",
    routes.settings_users_delete,
    methods=["DELETE"],
    dependencies=[routes.delete_access],
    name="bff_settings_users_delete",
)

router.add_api_route(
    "",
    routes.settings_users_patch,
    methods=["PATCH"],
    dependencies=[routes.write_access],
    name="bff_settings_users_patch",
)


def validate_permissions_patch(
    config: UserPermissionsPatchRequest, principal: Principal
) -> UserPermissionsPatchRequest:
    validate_grant(principal, config.permissions)
    return config


@router.patch(
    "/permissions",
    dependencies=[routes.write_access],
    name="bff_settings_users_permissions_patch",
)
async def settings_users_permissions_patch(
    config: Annotated[UserPermissionsPatchRequest, Depends(validate_permissions_patch)], principal: Principal
) -> UserSchema:
    patch = UserPatchRequest(permissions=config.permissions, expected_permissions=config.expected_permissions)
    return await routes.update_user(config.username, patch, principal)


@router.get(
    "/columns",
    dependencies=[routes.read_access],
    response_model_exclude_none=True,
)
async def settings_users_get_columns() -> DTColumns:
    columns = list(
        filter(
            None,
            [
                SettingsUsersColumns.username,
                SettingsUsersColumns.enabled,
                SettingsUsersColumns.permissions,
            ],
        )
    )
    return DTColumns(columns=columns)
