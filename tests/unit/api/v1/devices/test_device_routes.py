from typing import Any

import pytest
from httpx2 import AsyncClient

from goosebit.db.models import Device


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "/api/v1/devices/unknown-device",
        "/api/v1/devices/unknown-device/log",
        "/ui/bff/devices/unknown-device/log",
    ],
)
async def test_read_unknown_device_returns_404(async_client: AsyncClient, test_data: dict[str, Any], url: str) -> None:
    response = await async_client.get(url)

    assert response.status_code == 404
    # reading must not create the device
    assert await Device.get_or_none(id="unknown-device") is None


@pytest.mark.asyncio
async def test_read_known_device(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]

    response = await async_client.get(f"/api/v1/devices/{device.id}")
    assert response.status_code == 200
    assert response.json()["id"] == device.id

    response = await async_client.get(f"/api/v1/devices/{device.id}/log")
    assert response.status_code == 200
