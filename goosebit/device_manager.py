from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Awaitable, Callable, Optional

from aiocache import caches
from fastapi.requests import Request
from tortoise.expressions import Subquery
from tortoise.functions import Count

from goosebit.db.models import (
    Device,
    Hardware,
    Rollout,
    Software,
    UpdateModeEnum,
    UpdateStateEnum,
)
from goosebit.schema.updates import UpdateChunk
from goosebit.settings import config
from goosebit.util.version import Version

caches.set_config(
    {
        "default": {
            "cache": "aiocache.SimpleMemoryCache",
            "serializer": {"class": "aiocache.serializers.PickleSerializer"},
            "ttl": 600,
        },
    }
)


class HandlingType(StrEnum):
    SKIP = "skip"
    ATTEMPT = "attempt"
    FORCED = "forced"


class DeviceManager:
    _hardware_default = None

    _update_sources: list[Callable[[Request, Device], Awaitable[tuple[HandlingType, UpdateChunk | None]]]] = []
    _config_callbacks: list[Callable[[Device, dict[str, Any]], Awaitable[None]]] = []

    @staticmethod
    async def get_device(dev_id: str) -> Device:
        cache = caches.get("default")
        device = await cache.get(dev_id)
        if device:
            return device  # type: ignore[no-any-return]

        hardware = DeviceManager._hardware_default
        if hardware is None:
            hardware = (await Hardware.get_or_create(model="default", revision="default"))[0]
            DeviceManager._hardware_default = hardware

        device = (await Device.get_or_create(id=dev_id, defaults={"hardware": hardware}))[0]
        result = await cache.set(device.id, device, ttl=600)
        assert result, "device being cached"

        return device  # type: ignore[no-any-return]

    @staticmethod
    async def save_device(device: Device, update_fields: list[str]) -> None:
        await device.save(update_fields=update_fields)

        # only update cache after a successful database save
        result = await caches.get("default").set(device.id, device, ttl=600)
        assert result, "device being cached"

    @staticmethod
    async def update_auth_token(device: Device, auth_token: str) -> None:
        device.auth_token = auth_token
        await DeviceManager.save_device(device, update_fields=["auth_token"])

    @staticmethod
    async def update_force_update(device: Device, force_update: bool) -> None:
        device.force_update = force_update
        await DeviceManager.save_device(device, update_fields=["force_update"])

    @staticmethod
    async def update_sw_version(device: Device, version: str) -> None:
        device.sw_version = version
        await DeviceManager.save_device(device, update_fields=["sw_version"])

    @staticmethod
    async def update_hardware(device: Device, hardware: Hardware) -> None:
        device.hardware = hardware
        await DeviceManager.save_device(device, update_fields=["hardware"])

    @staticmethod
    async def update_device_state(device: Device, state: UpdateStateEnum) -> None:
        device.last_state = state
        await DeviceManager.save_device(device, update_fields=["last_state"])

    @staticmethod
    async def update_last_connection(device: Device, last_seen: int, last_ip: str | None = None) -> None:
        device.last_seen = last_seen
        if last_ip is None:
            await DeviceManager.save_device(device, update_fields=["last_seen"])
        elif ":" in last_ip:
            device.last_ipv6 = last_ip
            device.last_ip = None
            await DeviceManager.save_device(device, update_fields=["last_seen", "last_ipv6", "last_ip"])
        else:
            device.last_ip = last_ip
            device.last_ipv6 = None
            await DeviceManager.save_device(device, update_fields=["last_seen", "last_ip", "last_ipv6"])

    @staticmethod
    async def update_update(device: Device, update_mode: UpdateModeEnum, software: Software | None) -> None:
        device.assigned_software = software
        device.update_mode = update_mode
        if not update_mode == UpdateModeEnum.ROLLOUT:
            device.feed = None
        await DeviceManager.save_device(device, update_fields=["assigned_software_id", "update_mode", "feed"])

    @staticmethod
    async def update_name(device: Device, name: str) -> None:
        device.name = name
        await DeviceManager.save_device(device, update_fields=["name"])

    @staticmethod
    async def update_feed(device: Device, feed: str) -> None:
        device.feed = feed
        await DeviceManager.save_device(device, update_fields=["feed"])

    @staticmethod
    def add_config_callback(callback: Callable[[Device, dict[str, Any]], Awaitable[None]]) -> None:
        DeviceManager._config_callbacks.append(callback)

    @staticmethod
    def remove_config_callback(callback: Callable[[Device, dict[str, Any]], Awaitable[None]]) -> None:
        DeviceManager._config_callbacks.remove(callback)

    @staticmethod
    async def update_config_data(device: Device, **kwargs: dict[str, Any]) -> None:
        model = kwargs.get("hw_boardname") or "default"
        revision = kwargs.get("hw_revision") or "default"
        sw_version = kwargs.get("sw_version")

        await asyncio.gather(
            *[cb(device, **kwargs) for cb in DeviceManager._config_callbacks]  # type: ignore[call-arg]
        )

        hardware = (await Hardware.get_or_create(model=model, revision=revision))[0]
        modified = False

        if device.hardware != hardware:
            device.hardware = hardware
            modified = True

        if device.last_state == UpdateStateEnum.UNKNOWN:
            device.last_state = UpdateStateEnum.REGISTERED
            modified = True

        if device.sw_version != sw_version:
            device.sw_version = sw_version
            modified = True

        if modified:
            await DeviceManager.save_device(device, update_fields=["hardware_id", "last_state", "sw_version"])

    @staticmethod
    async def try_claim_update_slot(device: Device, max_concurrent: int) -> bool:
        """Atomically move the device into RESERVED to claim an update slot.

        Both RESERVED and RUNNING count against the cap. The device is promoted to
        RUNNING (and its log/progress reset) only once it reports progress.
        """
        # a device already holding a slot keeps it; swupdate needs the link re-served
        if device.last_state in (UpdateStateEnum.RESERVED, UpdateStateEnum.RUNNING):
            return True

        occupied = Subquery(
            Device.filter(last_state__in=[UpdateStateEnum.RESERVED, UpdateStateEnum.RUNNING])
            .annotate(count=Count("id"))
            .values("count")
        )
        # count occupied slots and claim in one statement: atomic on SQLite, ms-scale
        # residual race on PostgreSQL READ COMMITTED
        rowcount = (
            await Device.filter(
                id=device.id,
                last_state__not_in=[UpdateStateEnum.RESERVED, UpdateStateEnum.RUNNING],
            )
            .annotate(occupied=occupied)
            .filter(occupied__lt=max_concurrent)
            .update(last_state=UpdateStateEnum.RESERVED)
        )
        if rowcount != 1:
            return False

        device.last_state = UpdateStateEnum.RESERVED
        # the claim is already committed; only keep the cached copy coherent (no further
        # DB write).
        result = await caches.get("default").set(device.id, device, ttl=600)
        assert result, "device being cached"
        return True

    @staticmethod
    async def timeout_stale_updates() -> None:
        """Move RUNNING devices to TIMEOUT once they had no contact for their software's update_timeout."""
        now = round(time.time())
        min_timeout = min([config.default_update_timeout, *[s.update_timeout for s in await Software.all()]])

        stale = await Device.filter(
            last_state=UpdateStateEnum.RUNNING, last_seen__lt=now - min_timeout
        ).prefetch_related("running_software")
        for device in stale:
            software = device.running_software
            timeout = software.update_timeout if software else config.default_update_timeout
            if device.last_seen >= now - timeout:
                continue

            # only time out if the device did not report in the meantime
            rowcount = await Device.filter(
                id=device.id, last_state=UpdateStateEnum.RUNNING, last_seen=device.last_seen
            ).update(last_state=UpdateStateEnum.TIMEOUT)
            if rowcount != 1:
                continue

            device.last_state = UpdateStateEnum.TIMEOUT
            # also refreshes the cached copy with the new state
            await DeviceManager.update_log(device, f"Update timed out after {timeout} seconds without contact")

            # the rollout of the running update, even if it got paused or superseded in the meantime
            rollout = None
            if software and device.update_mode == UpdateModeEnum.ROLLOUT:
                rollout = await Rollout.filter(feed=device.feed, software=software).order_by("-created_at").first()
            if rollout:
                rollout.failure_count += 1
                if rollout.max_timeouts is not None:
                    # devices last seen before the rollout existed timed out on an earlier rollout
                    timed_out = await Device.filter(
                        update_mode=UpdateModeEnum.ROLLOUT,
                        feed=rollout.feed,
                        running_software_id=rollout.software_id,
                        last_state=UpdateStateEnum.TIMEOUT,
                        last_seen__gt=rollout.created_at.timestamp(),
                    ).count()
                    if timed_out > rollout.max_timeouts:
                        rollout.paused = True
                await rollout.save()

    @staticmethod
    async def deployment_action_start(device: Device, software: Software | None) -> None:
        device.last_log = ""
        device.progress = 0
        device.running_software = software
        await DeviceManager.save_device(device, update_fields=["last_log", "progress", "running_software_id"])

    @staticmethod
    async def deployment_action_success(device: Device) -> None:
        device.progress = 100
        await DeviceManager.save_device(device, update_fields=["progress"])

    @staticmethod
    async def get_rollout(device: Device) -> Rollout | None:
        if device.update_mode == UpdateModeEnum.ROLLOUT:
            return (  # type: ignore[no-any-return]
                await Rollout.filter(
                    feed=device.feed,
                    paused=False,
                    software__compatibility__devices__id=device.id,
                )
                .order_by("-created_at")
                .first()
                .prefetch_related("software")
            )

        return None

    @staticmethod
    async def _get_software(device: Device) -> Software | None:
        if device.update_mode == UpdateModeEnum.ROLLOUT:
            rollout = await DeviceManager.get_rollout(device)
            if not rollout or rollout.paused:
                return None
            await rollout.fetch_related("software")
            return rollout.software  # type: ignore[no-any-return]
        if device.update_mode == UpdateModeEnum.ASSIGNED:
            await device.fetch_related("assigned_software")
            return device.assigned_software  # type: ignore[no-any-return]

        if device.update_mode == UpdateModeEnum.LATEST:
            return await Software.latest(device)

        assert device.update_mode == UpdateModeEnum.PINNED
        return None

    @staticmethod
    async def get_target_software(devices: list[Device]) -> dict[str, Software | None]:
        """Resolve the target software of many devices with a constant number of queries.

        Same result as _get_software() per device, which needs several queries for every device and
        is too slow for device lists. Software is returned with its compatibility prefetched.
        """
        software_list = await Software.all().prefetch_related("compatibility")
        software_by_id = {s.id: s for s in software_list}
        compatible_hardware = {s.id: {hw.id for hw in s.compatibility} for s in software_list}
        # newest first, as get_rollout() picks the newest unpaused rollout
        rollouts = await Rollout.filter(paused=False).order_by("-created_at")
        latest_by_hardware: dict[int, Software | None] = {}

        def is_compatible(software_id: int, hardware_id: int) -> bool:
            return hardware_id in compatible_hardware.get(software_id, ())

        targets: dict[str, Software | None] = {}
        for device in devices:
            software: Software | None = None
            if device.update_mode == UpdateModeEnum.ASSIGNED:
                software = software_by_id.get(device.assigned_software_id)
            elif device.update_mode == UpdateModeEnum.ROLLOUT:
                rollout = next(
                    (r for r in rollouts if r.feed == device.feed and is_compatible(r.software_id, device.hardware_id)),
                    None,
                )
                if rollout is not None:
                    software = software_by_id.get(rollout.software_id)
            elif device.update_mode == UpdateModeEnum.LATEST:
                if device.hardware_id not in latest_by_hardware:
                    candidates = [sw for sw in software_list if is_compatible(sw.id, device.hardware_id)]
                    latest_by_hardware[device.hardware_id] = max(
                        candidates, key=lambda sw: Version.parse(sw.version), default=None
                    )
                software = latest_by_hardware[device.hardware_id]
            targets[device.id] = software
        return targets

    @staticmethod
    def add_update_source(
        source: Callable[[Request, Device], Awaitable[tuple[HandlingType, UpdateChunk | None]]],
    ) -> None:
        DeviceManager._update_sources.append(source)

    @staticmethod
    async def get_alt_src_updates(request: Request, device: Device) -> list[tuple[HandlingType, UpdateChunk | None]]:
        return await asyncio.gather(*[source(request, device) for source in DeviceManager._update_sources])

    @staticmethod
    async def get_update(device: Device) -> tuple[HandlingType, Software | None]:
        software = await DeviceManager._get_software(device)

        if software is None:
            handling_type = HandlingType.SKIP

        elif software.version == device.sw_version and not device.force_update:
            handling_type = HandlingType.SKIP

        elif device.last_state == UpdateStateEnum.ERROR and not device.force_update:
            handling_type = HandlingType.SKIP

        else:
            handling_type = HandlingType.FORCED

        return handling_type, software

    @staticmethod
    async def update_log(device: Device, log_data: str) -> None:
        if log_data is None:
            return

        if device.last_log is None:
            device.last_log = ""

        # SWUpdate-specific log parsing to report progress
        matches = re.findall(r"Downloaded (\d+)%", log_data)
        if matches:
            device.progress = matches[-1]

        timestamp = datetime.now(UTC).isoformat(timespec="seconds")
        device.last_log += "".join(f"[{timestamp}] {line}\n" for line in log_data.split("\n"))
        device.last_log = _truncate_log(device.last_log, config.device_log_max_size)

        await DeviceManager.save_device(device, update_fields=["progress", "last_log"])

    @staticmethod
    async def delete_devices(ids: list[str]) -> None:
        await Device.filter(id__in=ids).delete()
        for dev_id in ids:
            result = await caches.get("default").delete(dev_id)
            assert result == 1, "device has been cached"


LOG_TRUNCATED_MARKER = "[... older log output truncated ...]\n"


def _truncate_log(log: str, max_size: int | None) -> str:
    # keep the newest output; devices can send arbitrary amounts of log data
    if max_size is None or len(log) <= max_size:
        return log
    log = log[-max_size:]
    newline = log.find("\n")
    if newline != -1:
        log = log[newline + 1 :]  # do not start with a partial line
    return LOG_TRUNCATED_MARKER + log


async def get_device(dev_id: str) -> Device:
    return await DeviceManager.get_device(dev_id)


async def get_device_or_none(dev_id: str) -> Optional[Device]:
    return await Device.get_or_none(id=dev_id)  # type: ignore[no-any-return]
