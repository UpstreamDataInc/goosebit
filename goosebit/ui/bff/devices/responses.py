from __future__ import annotations

from enum import IntEnum
from typing import Any, Callable

from pydantic import BaseModel, Field
from tortoise.expressions import Q
from tortoise.queryset import QuerySet

from goosebit.db.models import (
    Device,
    Rollout,
    Software,
    UpdateModeEnum,
    UpdateStateEnum,
)
from goosebit.schema.devices import DeviceSchema
from goosebit.ui.bff.common.requests import DataTableRequest
from goosebit.util.version import Version

# Integer-enum columns displayed as text: search the term against the enum names, not the column.
ENUM_SEARCH_COLUMNS: dict[str, type[IntEnum]] = {
    "last_state": UpdateStateEnum,
    "update_mode": UpdateModeEnum,
}


# The target software column shows the software a device would get, which depends on its update mode (assigned,
# rollout, latest). Only assigned software is stored on the device, so this column is filtered in memory.
TARGET_SOFTWARE_COLUMN = "assigned_software__version"


async def _target_software_versions(devices: list[Device]) -> dict[str, str | None]:
    """Resolve the target software version of many devices with a constant number of queries.

    Mirrors DeviceManager._get_software(): resolving it per device took several queries for every
    device, which was too slow for the periodic table refresh with many devices.
    """
    software_list = await Software.all().prefetch_related("compatibility")
    software_by_id = {s.id: s for s in software_list}
    compatible_hardware = {s.id: {hw.id for hw in s.compatibility} for s in software_list}
    # newest first, as DeviceManager.get_rollout() picks the newest unpaused rollout
    rollouts = await Rollout.filter(paused=False).order_by("-created_at")
    latest_by_hardware: dict[int, Software | None] = {}

    def is_compatible(software_id: int, hardware_id: int) -> bool:
        return hardware_id in compatible_hardware.get(software_id, ())

    versions: dict[str, str | None] = {}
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
        versions[device.id] = software.version if software is not None else None
    return versions


def _enum_search_query(name: str, enum_cls: type[IntEnum], value: str) -> Q:
    # Substring match on enum display names ("err" -> ERROR); no match -> empty __in -> no rows.
    value = value.casefold()
    matches = [int(member) for member in enum_cls if value in str(member).casefold()]
    return Q(**{f"{name}__in": matches})


class BFFDeviceResponse(BaseModel):
    data: list[DeviceSchema]
    draw: int
    records_total: int = Field(serialization_alias="recordsTotal")
    records_filtered: int = Field(serialization_alias="recordsFiltered")

    @classmethod
    async def convert(
        cls, dt_query: DataTableRequest, query: QuerySet[Any], search_filter: Callable[[str], Any]
    ) -> "BFFDeviceResponse":
        total_records = await query.count()
        if dt_query.search.value:
            query = query.filter(search_filter(dt_query.search.value))

        target_software_search: str | None = None
        for column in dt_query.columns:
            if column.name == TARGET_SOFTWARE_COLUMN and column.search.value is not None:
                target_software_search = column.search.value
                continue
            enum_cls = ENUM_SEARCH_COLUMNS.get(column.name)
            if enum_cls is not None and column.search.value is not None:
                column_query = _enum_search_query(column.name, enum_cls, column.search.value)
            else:
                column_query = column.query
            query = query.filter(column_query)

        if dt_query.order_query:
            query = query.order_by(dt_query.order_query)

        if target_software_search is None:
            filtered_records = await query.count()

            if dt_query.length is not None:
                query = query.limit(dt_query.length)

            devices = await query.offset(dt_query.start).all()
        else:
            # resolve the target software of every remaining device, then filter and page in memory
            candidates = await query.all()
            versions = await _target_software_versions(candidates)
            value = target_software_search.casefold()
            devices = [d for d in candidates if value in (versions[d.id] or "").casefold()]
            filtered_records = len(devices)
            end = None if dt_query.length is None else dt_query.start + dt_query.length
            devices = devices[dt_query.start : end]

        data = [DeviceSchema.model_validate(d) for d in devices]

        return cls(data=data, draw=dt_query.draw, records_total=total_records, records_filtered=filtered_records)
