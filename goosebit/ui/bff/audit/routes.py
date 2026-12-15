from typing import Annotated

from fastapi import APIRouter, Depends
from tortoise.expressions import Q

from goosebit.api.v1.audit import routes
from goosebit.db.models import AuditLog
from goosebit.ui.bff.common.columns import AuditColumns
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.ui.bff.common.util import parse_datatables_query

from ..common.responses import DTColumns
from .responses import BFFAuditResponse

router = APIRouter(prefix="/audit", dependencies=[routes.read_access])


@router.get("")
async def audit_get(
    dt_query: Annotated[DataTableRequest, Depends(parse_datatables_query)], device: str | None = None
) -> BFFAuditResponse:
    return await audit_query(dt_query, device)


@router.api_route("", methods=["QUERY"])
async def audit_query(dt_query: DataTableRequest, device: str | None = None) -> BFFAuditResponse:
    def search_filter(search_value: str) -> Q:
        return (
            Q(actor__icontains=search_value)
            | Q(action__icontains=search_value)
            | Q(target__icontains=search_value)
            | Q(detail__icontains=search_value)
        )

    # the history of one device: what users did to it and what it reported.
    # A device ID can equal a username or a software version, hence the action prefix.
    query = AuditLog.filter(target=device, action__startswith="device.") if device else AuditLog.all()
    return await BFFAuditResponse.convert(dt_query, query, search_filter)


@router.get("/columns", response_model_exclude_none=True)
async def audit_get_columns() -> DTColumns:
    return DTColumns(
        columns=[
            AuditColumns.created_at,
            AuditColumns.source,
            AuditColumns.actor,
            AuditColumns.action,
            AuditColumns.target,
            AuditColumns.detail,
        ]
    )
