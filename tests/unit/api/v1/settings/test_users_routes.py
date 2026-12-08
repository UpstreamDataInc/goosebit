from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient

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
