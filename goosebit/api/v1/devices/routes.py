from __future__ import annotations

from fastapi import APIRouter, HTTPException, Security
from fastapi.requests import Request

from goosebit.api.responses import StatusResponse
from goosebit.audit import audit, audit_device, audit_many, device_snapshot
from goosebit.auth import can_read_device_tokens, validate_user_permissions
from goosebit.auth.permissions import DEVICE_PERMISSIONS
from goosebit.db.models import Device, Software, UpdateModeEnum
from goosebit.device_manager import DeviceManager
from goosebit.schema.devices import DeviceSchema, hide_auth_tokens
from goosebit.schema.software import SoftwareSchema

from . import device
from .requests import DevicesDeleteRequest, DevicesPatchRequest, DevicesPutRequest
from .responses import DevicesResponse

router = APIRouter(prefix="/devices", tags=["devices"])
read_access = Security(validate_user_permissions, scopes=[DEVICE_PERMISSIONS["read"]()])
write_access = Security(validate_user_permissions, scopes=[DEVICE_PERMISSIONS["write"]()])
delete_access = Security(validate_user_permissions, scopes=[DEVICE_PERMISSIONS["delete"]()])


@router.get("", dependencies=[read_access])
async def devices_get(request: Request) -> DevicesResponse:
    devices = await Device.all().prefetch_related("hardware", "assigned_software", "assigned_software__compatibility")
    response = DevicesResponse(devices=devices)
    response.devices = await set_target_software(response.devices, devices)
    hide_auth_tokens(response.devices, can_read_device_tokens(request.user))
    return response


async def set_target_software(schemas: list[DeviceSchema], devices: list[Device]) -> list[DeviceSchema]:
    """Show the software each device would get (depends on its update mode) as assigned software."""
    targets = await DeviceManager.get_target_software(devices)
    for schema in schemas:
        target = targets.get(schema.id)
        if target is not None:
            schema.assigned_software = SoftwareSchema.model_validate(target)
    return schemas


@router.delete("", dependencies=[delete_access])
async def devices_delete(request: Request, config: DevicesDeleteRequest) -> StatusResponse:
    deleted = await Device.filter(id__in=config.devices).values_list("id", flat=True)
    await DeviceManager.delete_devices(config.devices)
    await audit_many(request.user, "device.delete", deleted)
    return StatusResponse(success=True)


@router.patch("", dependencies=[write_access])
async def devices_patch(request: Request, config: DevicesPatchRequest) -> StatusResponse:
    for dev_id in config.devices:
        if await Device.get_or_none(id=dev_id) is None:
            raise HTTPException(404, f"Device with ID {dev_id} not found")
        device = await DeviceManager.get_device(dev_id)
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


@router.put("", dependencies=[write_access])
async def devices_put(request: Request, config: DevicesPutRequest) -> StatusResponse:
    for dev_id in config.devices:
        created = not await Device.exists(id=dev_id)
        device = await DeviceManager.get_device(dev_id)
        if created:
            await audit(request.user, "device.create", dev_id)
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


router.include_router(device.router)  # type: ignore[attr-defined]
