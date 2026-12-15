from typing import Annotated

from fastapi import APIRouter, Depends
from tortoise.expressions import Case, Q, RawSQL, When

from goosebit.api.v1.settings import routes as settings_routes
from goosebit.api.v1.settings.api_keys import routes
from goosebit.api.v1.settings.api_keys.responses import APIKeySummary
from goosebit.db.models import APIKey
from goosebit.ui.bff.common.columns import (
    SettingsAPIKeysColumns,
    orderable_names,
    searchable_names,
)
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.ui.bff.common.responses import DTColumns
from goosebit.ui.bff.common.util import parse_datatables_query

from .responses import BFFAPIKeysResponse

router = APIRouter(prefix="/api-keys")


@router.get("", dependencies=[routes.read_access])
async def settings_api_keys_get(
    dt_query: Annotated[DataTableRequest, Depends(parse_datatables_query)],
) -> BFFAPIKeysResponse:
    return await settings_api_keys_query(dt_query)


@router.api_route("", methods=["QUERY"], dependencies=[routes.read_access])
async def settings_api_keys_query(dt_query: DataTableRequest) -> BFFAPIKeysResponse:
    dt_query = dt_query.restricted(searchable_names(SettingsAPIKeysColumns), orderable_names(SettingsAPIKeysColumns))
    query = APIKey.all()
    total = await query.count()
    if dt_query.search.value:
        search = dt_query.search.value
        matches = Q(key_label__icontains=search) | Q(permission_text__icontains=search)
        for label, enabled in (("enabled", True), ("disabled", False)):
            if search.casefold() in label:
                matches |= Q(enabled=enabled)
        # Match the table's comma-joined permission list, preserving the order of the JSON array.
        if query.capabilities.dialect == "postgres":
            permission_text = RawSQL(
                "(SELECT string_agg(value, ',' ORDER BY ordinality) "
                "FROM jsonb_array_elements_text(permissions) WITH ORDINALITY)"
            )
        else:
            permission_text = RawSQL("(SELECT group_concat(value, ',') FROM json_each(permissions))")
        query = query.annotate(key_label=RawSQL("name || ' #' || id"), permission_text=permission_text).filter(matches)
    filtered = await query.count()
    ordering = []
    for order in dt_query.order:
        if order.name == "last_used_at":
            # "Never" sorts as the oldest value on both PostgreSQL and SQLite.
            query = query.annotate(has_usage=Case(When(last_used_at__isnull=True, then="0"), default="1"))
            ordering.append(f"{order.direction}has_usage")
        ordering.append(f"{order.direction}{order.name}")
    query = query.order_by(*(ordering or ["name"]), "id").offset(dt_query.start)
    if dt_query.length is not None:
        query = query.limit(dt_query.length)

    return BFFAPIKeysResponse(
        data=[APIKeySummary.model_validate(key) for key in await query],
        draw=dt_query.draw,
        records_total=total,
        records_filtered=filtered,
    )


@router.get("/columns", dependencies=[routes.read_access], response_model_exclude_none=True)
async def settings_api_keys_get_columns() -> DTColumns:
    columns = SettingsAPIKeysColumns
    return DTColumns(columns=[columns.name, columns.enabled, columns.permissions, columns.last_used_at])


router.add_api_route(
    "/permissions",
    settings_routes.settings_permissions_get,
    methods=["GET"],
    dependencies=[routes.write_access],
    name="bff_settings_api_keys_permissions_get",
    response_model_exclude_none=True,
)
router.add_api_route(
    "",
    routes.settings_api_keys_put,
    methods=["PUT"],
    status_code=201,
    dependencies=[routes.write_access],
    name="bff_settings_api_keys_put",
)
router.add_api_route(
    "",
    routes.settings_api_keys_bulk_patch,
    methods=["PATCH"],
    dependencies=[routes.write_access],
    name="bff_settings_api_keys_bulk_patch",
)
router.add_api_route(
    "",
    routes.settings_api_keys_bulk_delete,
    methods=["DELETE"],
    dependencies=[routes.delete_access],
    name="bff_settings_api_keys_bulk_delete",
)
router.add_api_route(
    "/{key_id}",
    routes.settings_api_keys_patch,
    methods=["PATCH"],
    dependencies=[routes.write_access],
    name="bff_settings_api_keys_patch",
)
router.add_api_route(
    "/{key_id}",
    routes.settings_api_keys_delete,
    methods=["DELETE"],
    dependencies=[routes.delete_access],
    name="bff_settings_api_keys_delete",
)
