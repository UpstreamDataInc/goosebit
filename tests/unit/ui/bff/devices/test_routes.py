from typing import Any

import pytest
from httpx2 import AsyncClient


@pytest.mark.asyncio
async def test_list_devices_id_asc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/devices?order[0][dir]=asc&order[0][name]=id")

    assert response.status_code == 200
    devices = response.json()["data"]
    assert len(devices) == 2
    assert devices[0]["id"] == test_data["device_rollout"].id
    assert devices[1]["id"] == test_data["device_assigned"].id


@pytest.mark.asyncio
async def test_list_devices_id_desc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/devices?order[0][dir]=desc&order[0][name]=id")

    assert response.status_code == 200
    devices = response.json()["data"]
    assert len(devices) == 2
    assert devices[0]["id"] == test_data["device_assigned"].id
    assert devices[1]["id"] == test_data["device_rollout"].id


def _target_search(value: str, **extra: Any) -> dict[str, Any]:
    return {
        "columns[0][data]": "assigned_software.version",
        "columns[0][name]": "assigned_software__version",
        "columns[0][search][value]": value,
        **extra,
    }


@pytest.mark.asyncio
async def test_list_devices_target_software_search_includes_rollout(
    async_client: AsyncClient, test_data: dict[str, Any]
) -> None:
    # device1 gets software "1" via rollout, device2 has it assigned; only the latter is stored on the device
    response = await async_client.get("/ui/bff/devices", params=_target_search("1"))

    assert response.status_code == 200
    result = response.json()
    assert result["recordsFiltered"] == 2
    assert {d["id"] for d in result["data"]} == {test_data["device_rollout"].id, test_data["device_assigned"].id}


@pytest.mark.asyncio
async def test_list_devices_target_software_search_no_match(
    async_client: AsyncClient, test_data: dict[str, Any]
) -> None:
    response = await async_client.get("/ui/bff/devices", params=_target_search("rc2"))

    assert response.status_code == 200
    result = response.json()
    assert result["recordsTotal"] == 2
    assert result["recordsFiltered"] == 0
    assert result["data"] == []


@pytest.mark.asyncio
async def test_list_devices_target_software_search_paging(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    params = _target_search("1", start=1, length=1, **{"order[0][name]": "id", "order[0][dir]": "asc"})
    response = await async_client.get("/ui/bff/devices", params=params)

    assert response.status_code == 200
    result = response.json()
    assert result["recordsFiltered"] == 2
    assert [d["id"] for d in result["data"]] == [test_data["device_assigned"].id]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ASSIGNED", "ROLLOUT", "LATEST", "PINNED"])
async def test_target_software_matches_device_manager(
    async_client: AsyncClient, test_data: dict[str, Any], mode: str
) -> None:
    from goosebit.db.models import Device, UpdateModeEnum
    from goosebit.device_manager import DeviceManager

    await Device.all().update(update_mode=UpdateModeEnum[mode])
    devices = await Device.all()

    targets = await DeviceManager.get_target_software(devices)

    for device in devices:
        _, software = await DeviceManager.get_update(await Device.get(id=device.id))
        expected = software.id if software is not None else None
        target = targets[device.id]
        assert (target.id if target is not None else None) == expected, device.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url, params",
    [
        ("/ui/bff/devices", {}),
        ("/ui/bff/devices", {**_target_search("1"), "length": 100}),
        ("/api/v1/devices", {}),
    ],
)
async def test_device_lists_do_not_resolve_target_software_per_device(
    async_client: AsyncClient, test_data: dict[str, Any], monkeypatch: Any, url: str, params: dict[str, Any]
) -> None:
    from goosebit.db.models import Device, Hardware
    from goosebit.device_manager import DeviceManager

    # resolving per device needs several queries each, which is too slow for >1000 devices
    async def fail(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("target software must not be resolved per device")

    hardware = await Hardware.first()
    for i in range(20):
        await Device.create(id=f"bulk-{i:02d}", hardware=hardware, feed="default")
    monkeypatch.setattr(DeviceManager, "get_update", fail)

    response = await async_client.get(url, params=params)
    assert response.status_code == 200
