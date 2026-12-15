from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Security
from fastapi.requests import Request

from goosebit.auth import validate_user_permissions
from goosebit.auth.permissions import AUDIT_PERMISSIONS
from goosebit.db.models import AuditLog

from .responses import AuditResponse

router = APIRouter(prefix="/audit", tags=["audit"])
read_access = Security(validate_user_permissions, scopes=[AUDIT_PERMISSIONS["read"]()])


@router.get("", dependencies=[read_access])
async def audit_get(
    _: Request,
    device: str | None = None,
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> AuditResponse:
    """The newest entries first: all of them, or the history of one device."""
    # a device ID can equal a username or a software version, hence the action prefix
    query = AuditLog.filter(target=device, action__startswith="device.") if device else AuditLog.all()
    if since:
        query = query.filter(created_at__gte=since)
    return AuditResponse(audit=await query.order_by("-created_at", "-id").limit(limit))
