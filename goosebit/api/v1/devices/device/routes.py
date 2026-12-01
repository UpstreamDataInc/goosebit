from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Security
from fastapi.requests import Request

from goosebit.api.v1.devices.device.responses import DeviceLogResponse
from goosebit.auth import can_read_device_tokens, validate_user_permissions
from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.db import Device  # type: ignore[attr-defined]
from goosebit.device_manager import get_device_or_none
from goosebit.schema.devices import DeviceSchema, hide_auth_tokens

router = APIRouter(prefix="/{dev_id}")


@router.get(
    "",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["device"]["read"]()])],
)
async def device_get(request: Request, device: Device | None = Depends(get_device_or_none)) -> DeviceSchema:
    if device is None:
        raise HTTPException(404)
    await device.fetch_related("assigned_software", "assigned_software__compatibility", "hardware")
    schema = DeviceSchema.model_validate(device)
    hide_auth_tokens([schema], can_read_device_tokens(request.user))
    return schema


@router.get(
    "/log",
    dependencies=[Security(validate_user_permissions, scopes=[GOOSEBIT_PERMISSIONS["device"]["read"]()])],
)
async def device_logs(_: Request, device: Device | None = Depends(get_device_or_none)) -> DeviceLogResponse:
    if device is None:
        raise HTTPException(404)
    return DeviceLogResponse(log=device.last_log, progress=device.progress)
