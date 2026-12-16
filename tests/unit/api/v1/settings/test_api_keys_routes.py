from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit import app
from goosebit.db.models import APIKey, Device, Hardware
from goosebit.users import create_user

API_KEYS = "/api/v1/settings/api-keys"
UI_API_KEYS = "/ui/bff/settings/api-keys"
DEVICE_READ = "goosebit.device.read"
SOFTWARE_READ = "goosebit.software.read"


def test_openapi_documents_bearer_auth_without_login() -> None:
    schema = app.openapi()
    assert "/login" not in schema["paths"]
    assert schema["paths"]["/api/v1/devices"]["get"]["security"] == [{"BearerAuth": []}]
    assert schema["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"


@pytest.mark.asyncio
async def test_api_key_lifecycle(async_client: Any, test_app: Any) -> None:
    hardware = await Hardware.create(model="test-board", revision="1")
    await Device.create(id="key-test-device", hardware=hardware, auth_token="test-device-token")
    device_url = "/api/v1/devices/key-test-device"
    assert (await async_client.get(device_url)).json()["auth_token"] == "test-device-token"

    created = await async_client.put(UI_API_KEYS, json={"name": "Inventory", "permissions": [DEVICE_READ]})
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    data = created.json()
    assert data["last_used_at"] is None
    assert data["enabled"]
    secret = data.pop("key")
    key = await APIKey.get(id=data["id"])
    assert key.secret_hash != secret
    assert (await async_client.get(API_KEYS)).json() == [data]

    key_url = f"{API_KEYS}/{key.id}"
    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://test", headers={"Authorization": f"Bearer {secret}"}
    ) as client:
        assert (await client.get("/ui/bff/settings/api-keys")).status_code == 401
        # Even with a privileged session cookie, the explicit API key determines permissions.
        client.cookies.update(async_client.cookies)
        assert (await client.get("/api/v1/software")).status_code == 403
        device = await client.get(device_url)
        assert device.status_code == 200
        assert device.json()["auth_token"] is None
        [listed] = (await async_client.get(UI_API_KEYS)).json()["data"]
        assert listed["last_used_at"] is not None
        assert secret not in str(listed)

        edited = await async_client.patch(key_url, json={"name": "Release bot", "permissions": [SOFTWARE_READ]})
        assert edited.status_code == 200
        assert edited.json()["name"] == "Release bot"
        assert (await client.get("/api/v1/devices")).status_code == 403
        assert (await client.get("/api/v1/software")).status_code == 200

        assert (await async_client.patch(key_url, json={"enabled": False})).status_code == 200
        await key.refresh_from_db()
        last_used = key.last_used_at
        assert (await client.get("/api/v1/software")).status_code == 401
        await key.refresh_from_db()
        assert key.last_used_at == last_used

        assert (await async_client.patch(key_url, json={"enabled": True})).status_code == 200
        assert (await client.get("/api/v1/software")).status_code == 200
        assert (await async_client.delete(key_url)).status_code == 200
        assert (await client.get("/api/v1/software")).status_code == 401
        assert (await async_client.get(API_KEYS)).json() == []


@pytest.mark.asyncio
async def test_api_key_management_respects_permissions(async_client: Any, test_app: Any) -> None:
    await create_user("key-manager", "test", ["goosebit.settings.api_keys", DEVICE_READ])
    restricted = await async_client.put(API_KEYS, json={"name": "Privileged", "permissions": ["*"]})
    key_url = f"{API_KEYS}/{restricted.json()['id']}"

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as manager:
        assert (await manager.post("/login", data={"username": "key-manager", "password": "test"})).status_code == 200
        settings = await manager.get("/ui/settings")
        assert settings.status_code == 200
        assert 'id="settings-api-keys-tab"' in settings.text
        assert 'id="settings-users-tab"' not in settings.text

        assert (await manager.get(API_KEYS)).status_code == 200
        assert (
            await manager.put(API_KEYS, json={"name": "Unknown", "permissions": ["goosebit.unknown"]})
        ).status_code == 422
        assert (await manager.put(API_KEYS, json={"name": "Too broad", "permissions": ["*"]})).status_code == 403
        assert (await manager.patch(key_url, json={"enabled": False})).status_code == 403
        assert (await manager.delete(key_url)).status_code == 403

        allowed = await manager.put(API_KEYS, json={"name": "Read", "permissions": [DEVICE_READ], "enabled": False})
        assert allowed.status_code == 201
        assert not allowed.json()["enabled"]
        allowed_url = f"{API_KEYS}/{allowed.json()['id']}"
        assert (await manager.patch(allowed_url, json={"permissions": [SOFTWARE_READ]})).status_code == 403
        assert (await manager.delete(allowed_url)).status_code == 200


@pytest.mark.asyncio
async def test_bulk_api_key_management_is_atomic(async_client: AsyncClient, test_app: Any) -> None:
    await create_user("key-manager", "test", ["goosebit.settings.api_keys", DEVICE_READ])
    created = [
        await async_client.put(API_KEYS, json={"name": name, "permissions": permissions})
        for name, permissions in [("First", [DEVICE_READ]), ("Second", [DEVICE_READ]), ("Privileged", ["*"])]
    ]
    first, second, privileged = [response.json()["id"] for response in created]

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as manager:
        assert (await manager.post("/login", data={"username": "key-manager", "password": "test"})).status_code == 200
        mixed = {"ids": [first, privileged]}
        assert (await manager.patch(API_KEYS, json={**mixed, "enabled": False})).status_code == 403
        assert (await manager.request("DELETE", API_KEYS, json=mixed)).status_code == 403
        missing = {"ids": [first, privileged + 1], "enabled": False}
        assert (await manager.patch(API_KEYS, json=missing)).status_code == 404
        assert (await APIKey.get(id=first)).enabled

        selected = {"ids": [first, second, first]}
        assert (await manager.patch(UI_API_KEYS, json={**selected, "enabled": False})).status_code == 200
        assert await APIKey.filter(id__in=[first, second], enabled=False).count() == 2
        assert (await manager.request("DELETE", UI_API_KEYS, json=selected)).status_code == 200
        assert await APIKey.filter(id__in=[first, second]).count() == 0
        assert (await APIKey.get(id=privileged)).enabled
