from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.users import create_user


@pytest.mark.asyncio
async def test_list_users_username_asc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/settings/users?order[0][dir]=asc&order[0][name]=username")

    assert response.status_code == 200
    users = response.json()["data"]
    assert len(users) == 2
    assert users[0]["username"] == test_data["user_admin"].username
    assert users[1]["username"] == test_data["user_read_only"].username


@pytest.mark.asyncio
async def test_list_users_username_desc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/settings/users?order[0][dir]=desc&order[0][name]=username")

    assert response.status_code == 200
    users = response.json()["data"]
    assert len(users) == 2
    assert users[0]["username"] == test_data["user_read_only"].username
    assert users[1]["username"] == test_data["user_admin"].username


@pytest.mark.asyncio
async def test_edit_user_permissions_applies_to_existing_session(async_client: AsyncClient, test_app: Any) -> None:
    username = "device.reader@example.test"
    await create_user(username, "test", ["goosebit.device.read"])
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as user:
        assert (await user.post("/login", data={"username": username, "password": "test"})).status_code == 200
        assert (await user.get("/api/v1/devices")).status_code == 200
        assert (await user.get("/api/v1/software")).status_code == 403

        endpoint = "/ui/bff/settings/users/permissions"
        permissions = ["goosebit.software.read"]
        assert (await user.patch(endpoint, json={"username": username, "permissions": permissions})).status_code == 403
        updated = await async_client.patch(endpoint, json={"username": username, "permissions": permissions})
        assert updated.status_code == 200
        assert updated.json() == {"username": username, "enabled": True, "permissions": permissions}

        assert (await user.get("/api/v1/devices")).status_code == 403
        assert (await user.get("/api/v1/software")).status_code == 200


@pytest.mark.asyncio
async def test_stale_user_permission_edit_preserves_newer_changes(async_client: AsyncClient) -> None:
    original = ["goosebit.*.read", "!goosebit.device.delete"]
    user = await create_user("reader", "test", original)
    endpoint = "/ui/bff/settings/users/permissions"
    first = [*original, "goosebit.rollout.write"]
    edit = {"username": user.username, "expected_permissions": original}
    updated = await async_client.patch(endpoint, json={**edit, "permissions": first})
    assert updated.status_code == 200

    stale = await async_client.patch(endpoint, json={**edit, "permissions": [*original, "goosebit.device.write"]})
    assert stale.status_code == 409
    await user.refresh_from_db()
    assert user.permissions == first

    retry = await async_client.patch(
        endpoint, json={"username": user.username, "expected_permissions": first, "permissions": original}
    )
    assert retry.status_code == 200
    assert retry.json()["permissions"] == original


@pytest.mark.asyncio
async def test_edit_user_preserves_intermediate_wildcard(async_client: AsyncClient) -> None:
    await create_user("reader", "test", ["goosebit.*.read"])
    endpoint = "/ui/bff/settings/users/permissions"
    permissions = ["goosebit.*.read", "goosebit.device.write", "!goosebit.*.delete"]
    updated = await async_client.patch(endpoint, json={"username": "reader", "permissions": permissions})
    assert updated.status_code == 200
    assert updated.json()["permissions"] == permissions

    invalid = await async_client.patch(endpoint, json={"username": "reader", "permissions": ["goosebit.*.missing"]})
    assert invalid.status_code == 422
