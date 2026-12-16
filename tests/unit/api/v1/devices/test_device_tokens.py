from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.users import create_user

DEVICE = GOOSEBIT_PERMISSIONS["device"]
TOKEN = DEVICE["token"]()


async def _tokens_seen(app: Any, device_id: str, permissions: list[str]) -> list[str | None]:
    await create_user("tokens@goosebit.test", "tokens", permissions)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/login", data={"username": "tokens@goosebit.test", "password": "tokens"})
        assert response.status_code == 200
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}

        single = await client.get(f"/api/v1/devices/{device_id}", headers=headers)
        listed = await client.get("/api/v1/devices", headers=headers)
        table = await client.get("/ui/bff/devices", headers=headers)

    assert single.status_code == listed.status_code == table.status_code == 200
    return [
        single.json()["auth_token"],
        next(d["auth_token"] for d in listed.json()["devices"] if d["id"] == device_id),
        next(d["auth_token"] for d in table.json()["data"] if d["id"] == device_id),
    ]


def test_token_permission_name() -> None:
    assert TOKEN == "goosebit.device.token"


@pytest.mark.asyncio
async def test_device_read_does_not_return_tokens(test_app: Any, test_data: dict[str, Any]) -> None:
    device = test_data["device_authentication"]
    assert await _tokens_seen(test_app, device.id, [DEVICE["read"]()]) == [None, None, None]


@pytest.mark.asyncio
async def test_token_permission_returns_tokens(test_app: Any, test_data: dict[str, Any]) -> None:
    device = test_data["device_authentication"]
    tokens = await _tokens_seen(test_app, device.id, [DEVICE["read"](), TOKEN])
    assert tokens == [device.auth_token] * 3


@pytest.mark.asyncio
async def test_device_permission_with_token_denial(test_app: Any, test_data: dict[str, Any]) -> None:
    device = test_data["device_authentication"]
    assert await _tokens_seen(test_app, device.id, [DEVICE(), f"!{TOKEN}"]) == [None, None, None]


@pytest.mark.asyncio
async def test_parent_permission_includes_tokens(test_app: Any, test_data: dict[str, Any]) -> None:
    device = test_data["device_authentication"]
    assert await _tokens_seen(test_app, device.id, [DEVICE()]) == [device.auth_token] * 3
