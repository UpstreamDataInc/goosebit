from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.db.models import User
from goosebit.users import create_user


@pytest.mark.asyncio
async def test_create_user(async_client: Any, test_data: Any) -> None:
    user_to_create = {"username": "created@goosebit.test", "permissions": [GOOSEBIT_PERMISSIONS["device"]["read"]()]}

    response = await async_client.put("/api/v1/settings/users", json={"password": "testcreated", **user_to_create})
    assert response.status_code == 200

    user_to_create["enabled"] = True  # type: ignore[assignment]

    response = await async_client.get("/api/v1/settings/users")
    users = response.json()
    assert user_to_create in users["users"]


@asynccontextmanager
async def _client_for(app: Any, username: str, password: str) -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/login", data={"username": username, "password": password})
        assert response.status_code == 200
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        yield client


@pytest.mark.asyncio
async def test_create_user_unknown_permission_rejected(async_client: Any, test_data: Any) -> None:
    response = await async_client.put(
        "/api/v1/settings/users",
        json={"username": "x@goosebit.test", "password": "x", "permissions": ["goosebit.nonexistent"]},
    )
    assert response.status_code == 422
    assert await User.get_or_none(username="x@goosebit.test") is None


@pytest.mark.asyncio
async def test_create_user_cannot_escalate(test_app: Any, test_data: Any) -> None:
    # admin@goosebit.test holds "goosebit" but not "*"
    async with _client_for(test_app, "admin@goosebit.test", "testadmin") as client:
        response = await client.put(
            "/api/v1/settings/users", json={"username": "root@goosebit.test", "password": "x", "permissions": ["*"]}
        )
        assert response.status_code == 403
        assert await User.get_or_none(username="root@goosebit.test") is None

        response = await client.put(
            "/api/v1/settings/users",
            json={
                "username": "ok@goosebit.test",
                "password": "x",
                "permissions": [GOOSEBIT_PERMISSIONS["device"]["read"]()],
            },
        )
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_cannot_modify_more_privileged_user(test_app: Any, test_data: Any) -> None:
    # test_data replaces the database, so create the privileged user here
    await create_user("root@goosebit.test", "root", ["*"])

    async with _client_for(test_app, "admin@goosebit.test", "testadmin") as client:
        response = await client.patch(
            "/api/v1/settings/users", json={"usernames": ["root@goosebit.test"], "enabled": False}
        )
        assert response.status_code == 403
        response = await client.request("DELETE", "/api/v1/settings/users", json={"usernames": ["root@goosebit.test"]})
        assert response.status_code == 403
        assert await User.get_or_none(username="root@goosebit.test") is not None

        # less privileged users can be managed
        response = await client.patch(
            "/api/v1/settings/users", json={"usernames": ["read_only@goosebit.test"], "enabled": False}
        )
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_cannot_modify_own_user(test_app: Any, test_data: Any) -> None:
    async with _client_for(test_app, "admin@goosebit.test", "testadmin") as client:
        response = await client.request("DELETE", "/api/v1/settings/users", json={"usernames": ["admin@goosebit.test"]})
        assert response.status_code == 403
        response = await client.patch(
            "/api/v1/settings/users", json={"usernames": ["admin@goosebit.test"], "enabled": False}
        )
        assert response.status_code == 403

    assert await User.get_or_none(username="admin@goosebit.test") is not None


@pytest.mark.asyncio
async def test_edit_users_permissions_respects_grant_and_account_limits(test_app: Any) -> None:
    device_read = GOOSEBIT_PERMISSIONS["device"]["read"]()
    user_write = GOOSEBIT_PERMISSIONS["settings"]["users"]["write"]()
    await create_user("manager", "test", [user_write, device_read])
    await create_user("device-reader", "test", [device_read])
    endpoint = "/api/v1/settings/users"

    async with _client_for(test_app, "manager", "test") as client:
        assert (await client.patch(f"{endpoint}/manager", json={"permissions": []})).status_code == 403
        assert (await client.patch(f"{endpoint}/testing@goosebit.test", json={"permissions": []})).status_code == 403
        assert (await client.patch(f"{endpoint}/device-reader", json={"permissions": ["*"]})).status_code == 403
        assert (await client.patch(f"{endpoint}/device-reader", json={"permissions": ["unknown"]})).status_code == 422
        assert (await client.patch(f"{endpoint}/missing", json={"permissions": []})).status_code == 404
        assert (await client.patch(f"{endpoint}/device-reader", json={"permissions": []})).status_code == 200


@pytest.mark.asyncio
async def test_bulk_and_individual_user_actions_require_their_own_permissions(test_app: Any) -> None:
    endpoint = "/api/v1/settings/users"
    await create_user("writer", "test", ["goosebit.settings.users.write"])
    await create_user("deleter", "test", ["goosebit.settings.users.delete"])
    await create_user("first", "test", [])
    await create_user("team/second", "test", [])
    second = f"{endpoint}/team%2Fsecond"
    selected = {"usernames": ["first", "team/second"]}

    async with _client_for(test_app, "writer", "test") as client:
        missing = {"usernames": ["first", "missing"], "enabled": False}
        assert (await client.patch(endpoint, json=missing)).status_code == 404
        assert (await User.get(username="first")).enabled
        assert (await client.patch(endpoint, json={**selected, "enabled": False})).status_code == 200
        assert not (await User.get(username="first")).enabled
        assert not (await User.get(username="team/second")).enabled
        enabled = await client.patch(second, json={"enabled": True})
        assert enabled.status_code == 200
        assert enabled.json()["enabled"]
        assert (await client.delete(second)).status_code == 403

    async with _client_for(test_app, "deleter", "test") as client:
        assert (await client.patch(endpoint, json={**selected, "enabled": True})).status_code == 403
        assert (await client.delete(second)).status_code == 200
        assert (await client.delete(second)).status_code == 404
        assert (await client.request("DELETE", endpoint, json=selected)).status_code == 200
        assert not await User.filter(username__in=selected["usernames"]).exists()
