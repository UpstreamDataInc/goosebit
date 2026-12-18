from __future__ import annotations

import logging
from typing import Any

from goosebit.db.models import (
    APIKey,
    AuditLog,
    Device,
    Hardware,
    Rollout,
    Software,
    UpdateStateEnum,
    User,
)
from goosebit.schema.software import mask_url_password

logger = logging.getLogger(__name__)


def api_key_target(key: APIKey) -> str:
    return f"#{key.id} {key.name}"  # key names are not unique


def _actor(by: User | APIKey) -> dict[str, str]:
    if isinstance(by, APIKey):
        return {"source": "api_key", "actor": api_key_target(by)[:255]}
    return {"source": "user", "actor": by.username}


async def audit(by: User | APIKey, action: str, target: str, detail: str | None = None) -> None:
    await AuditLog.create(**_actor(by), action=action, target=target[:255], detail=detail)


def change(old: Any, new: Any) -> str:
    return f"{'-' if old is None else old} → {'-' if new is None else new}"


async def device_event(device: Device, action: str, detail: str | None = None) -> None:
    """Log something the device itself reported."""
    try:
        await AuditLog.create(source="device", actor=device.id, action=action, target=device.id, detail=detail)
    except Exception:
        # the device's request has already been applied: failing it now would only make the device repeat it
        logger.exception(f"Audit entry lost, device={device.id}, action={action}, detail={detail}")


def device_config(device: Device) -> tuple[UpdateStateEnum, int, str | None]:
    return device.last_state, device.hardware_id, device.sw_version


async def device_config_events(device: Device, before: tuple[UpdateStateEnum, int, str | None]) -> None:
    """Log what the config data sent by the device changed since `before = device_config(device)`."""
    old_state, old_hardware_id, old_sw_version = before
    if before == device_config(device):
        return
    hardware = await Hardware.get(id=device.hardware_id)
    if old_state == UpdateStateEnum.UNKNOWN:
        detail = f"{hardware.model} {hardware.revision}, software {device.sw_version or '-'}"
        await device_event(device, "device.registered", detail)
        return
    if old_hardware_id != hardware.id:
        old = await Hardware.get(id=old_hardware_id)
        detail = change(f"{old.model} {old.revision}", f"{hardware.model} {hardware.revision}")
        await device_event(device, "device.hardware", detail)
    if old_sw_version != device.sw_version:
        await device_event(device, "device.sw_version", change(old_sw_version, device.sw_version))


async def audit_many(by: User | APIKey, action: str, targets: list[str]) -> None:
    await AuditLog.bulk_create([AuditLog(**_actor(by), action=action, target=t[:255]) for t in targets])


async def audit_update(by: User | APIKey, kind: str, target: str, old: dict[str, Any], new: dict[str, Any]) -> None:
    """Log each field of a user or API key that `new` changed from `old`."""
    for field, value in new.items():
        if old[field] == value:
            continue
        if field == "enabled":
            await audit(by, f"{kind}.enable" if value else f"{kind}.disable", target)
        elif field == "permissions":
            await audit(by, f"{kind}.permissions", target, change(", ".join(old[field]), ", ".join(value)))
        else:
            await audit(by, f"{kind}.{field}", target, change(old[field], value))


async def sso_event(user: User, action: str, detail: str | None = None) -> None:
    """Log what a sign-in through SSO did to the account."""
    await AuditLog.create(source="sso", actor=user.username, action=action, target=user.username, detail=detail)


async def audit_software(by: User | APIKey, action: str, software: Software) -> None:
    await audit(by, action, software.version, mask_url_password(software.path_user))


def rollout_target(rollout: Rollout) -> str:
    return f"#{rollout.id} {rollout.name}" if rollout.name else f"#{rollout.id}"


def device_snapshot(device: Device) -> dict[str, Any]:
    return {
        "feed": device.feed,
        "update_mode": (device.update_mode, device.assigned_software_id),
        "name": device.name,
        "force_update": device.force_update,
        "auth_token": device.auth_token,
    }


async def audit_device(by: User | APIKey, before: dict[str, Any], device: Device) -> None:
    """Log every field that differs from the snapshot, then move the snapshot on.

    Called after each saved change, so a later failure in the same request loses no entry.
    """
    after = device_snapshot(device)
    for field, new in after.items():
        old = before[field]
        if old == new:
            continue
        if field == "auth_token":
            detail = "changed"  # the token is a secret
        elif field == "update_mode":
            detail = str(device.update_mode).lower()
            if device.assigned_software is not None:
                detail += f" {device.assigned_software.version}"
        else:
            detail = change(old, new)
        await audit(by, f"device.{field}", device.id, detail)
    before.update(after)
