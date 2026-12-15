from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.requests import Request
from tortoise.expressions import Q

from goosebit.api.responses import StatusResponse
from goosebit.api.v1.devices import routes
from goosebit.audit import audit_device, device_snapshot
from goosebit.auth import can_read_device_tokens
from goosebit.db.models import Device, Software, UpdateModeEnum
from goosebit.device_manager import DeviceManager, get_device
from goosebit.schema.devices import hide_auth_tokens
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.ui.bff.common.util import parse_datatables_query

from ..common.columns import DeviceColumns
from ..common.responses import DTColumns
from . import device
from .requests import DevicesPatchRequest
from .responses import BFFDeviceResponse

router = APIRouter(prefix="/devices")
router.include_router(device.router)  # type: ignore[attr-defined]


@router.get("", dependencies=[routes.read_access])
async def devices_get(
    request: Request, dt_query: Annotated[DataTableRequest, Depends(parse_datatables_query)]
) -> BFFDeviceResponse:
    return await devices_post(request, dt_query)


@router.api_route(
    "",
    methods=["QUERY"],
    dependencies=[routes.read_access],
)
@router.post("", dependencies=[routes.read_access])
async def devices_post(request: Request, dt_query: DataTableRequest) -> BFFDeviceResponse:
    def search_filter(search_value: str) -> Q:
        return (
            Q(id__icontains=search_value)
            | Q(name__icontains=search_value)
            | Q(hardware__model__icontains=search_value)
            | Q(hardware__revision__icontains=search_value)
            | Q(feed__icontains=search_value)
            | Q(sw_version__icontains=search_value)
            | Q(assigned_software__version__icontains=search_value)
            | Q(last_ip__icontains=search_value)
        )

    query = Device.all().prefetch_related("assigned_software", "hardware", "assigned_software__compatibility")

    response = await BFFDeviceResponse.convert(dt_query, query, search_filter)

    devices = await Device.filter(id__in=[d.id for d in response.data])
    response.data = await routes.set_target_software(response.data, devices)
    hide_auth_tokens(response.data, can_read_device_tokens(request.user))
    return response


@router.patch("", dependencies=[routes.write_access])
async def devices_patch(request: Request, config: DevicesPatchRequest) -> StatusResponse:
    for dev_id in config.devices:
        if await Device.get_or_none(id=dev_id) is None:
            raise HTTPException(404, f"Device with ID {dev_id} not found")
        device = await get_device(dev_id)
        before = device_snapshot(device)
        if config.feed is not None:
            await DeviceManager.update_feed(device, config.feed)
            await audit_device(request.user, before, device)
        if config.software is not None:
            if config.software == "rollout":
                await DeviceManager.update_update(device, UpdateModeEnum.ROLLOUT, None)
            elif config.software == "latest":
                await DeviceManager.update_update(device, UpdateModeEnum.LATEST, None)
            else:
                software = await Software.get_or_none(id=config.software)
                await DeviceManager.update_update(device, UpdateModeEnum.ASSIGNED, software)
            await audit_device(request.user, before, device)
        if config.pinned is not None:
            await DeviceManager.update_update(device, UpdateModeEnum.PINNED, None)
            await audit_device(request.user, before, device)
        if config.name is not None:
            await DeviceManager.update_name(device, config.name)
            await audit_device(request.user, before, device)
        if config.force_update is not None:
            await DeviceManager.update_force_update(device, config.force_update)
            await audit_device(request.user, before, device)
        if config.auth_token is not None:
            await DeviceManager.update_auth_token(device, config.auth_token)
            await audit_device(request.user, before, device)
    return StatusResponse(success=True)


router.add_api_route(
    "",
    routes.devices_delete,
    methods=["DELETE"],
    dependencies=[routes.delete_access],
    name="bff_devices_delete",
)


@router.get(
    "/columns",
    dependencies=[routes.read_access],
    response_model_exclude_none=True,
)
async def devices_get_columns(request: Request) -> DTColumns:
    config = request.scope["config"]
    columns = list(
        filter(
            None,
            [
                DeviceColumns.id,
                DeviceColumns.name,
                DeviceColumns.hw_model,
                DeviceColumns.hw_revision,
                DeviceColumns.feed,
                DeviceColumns.sw_version,
                DeviceColumns.sw_target_version,
                DeviceColumns.update_mode,
                DeviceColumns.last_state,
                DeviceColumns.force_update,
                DeviceColumns.progress,
                DeviceColumns.last_ip if config.track_device_ip else None,
                DeviceColumns.polling,
                DeviceColumns.last_seen,
            ],
        )
    )
    return DTColumns(columns=columns)
