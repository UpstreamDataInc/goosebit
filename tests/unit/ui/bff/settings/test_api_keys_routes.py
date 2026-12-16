from datetime import datetime, timezone
from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.auth.api_keys import create_api_key
from goosebit.db.models import APIKey
from goosebit.users import create_user

BFF_API_KEYS = "/ui/bff/settings/api-keys"
PUBLIC_API_KEYS = "/api/v1/settings/api-keys"
DEVICE_READ = "goosebit.device.read"


@pytest.mark.asyncio
async def test_api_keys_datatable(async_client: AsyncClient) -> None:
    for name in ("Fleet north", "Fleet south", "Release bot"):
        response = await async_client.put(PUBLIC_API_KEYS, json={"name": name, "permissions": [DEVICE_READ]})
        assert response.status_code == 201

    columns = (await async_client.get(f"{BFF_API_KEYS}/columns")).json()["columns"]
    assert [column["data"] for column in columns] == ["name", "enabled", "permissions", "last_used_at"]
    assert next(column["title"] for column in columns if column["data"] == "enabled") == "Enabled"

    response = await async_client.request(
        "QUERY",
        BFF_API_KEYS,
        json={
            "draw": 4,
            "search": {"value": "fleet"},
            "order": [{"name": "secret_hash", "dir": "desc"}, {"name": "name", "dir": "desc"}],
            "start": 1,
            "length": 1,
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert result["draw"] == 4
    assert result["recordsTotal"] == 3
    assert result["recordsFiltered"] == 2
    [key] = result["data"]
    assert key["name"] == "Fleet north"
    assert set(key) == {"id", "name", "permissions", "enabled", "last_used_at"}

    response = await async_client.get(
        BFF_API_KEYS, params={"order[0][name]": "name", "order[0][dir]": "asc", "length": -1}
    )
    assert response.status_code == 200
    assert [item["name"] for item in response.json()["data"]] == ["Fleet north", "Fleet south", "Release bot"]

    for search, count in (("DEVICE.READ", 3), ("enabled", 3), ("disabled", 0)):
        response = await async_client.request("QUERY", BFF_API_KEYS, json={"search": {"value": search}})
        assert response.json()["recordsFiltered"] == count


@pytest.mark.asyncio
async def test_api_keys_search_displayed_permissions(async_client: AsyncClient) -> None:
    permissions = [DEVICE_READ, "goosebit.software.read"]
    await create_api_key("Reports", permissions, enabled=True)
    await create_api_key("Reversed", permissions[::-1], enabled=True)
    await create_api_key("Draft [empty]", [], enabled=False)

    for search, expected in ((",".join(permissions).upper(), ["Reports"]), ("[", ["Draft [empty]"]), ('"', [])):
        response = await async_client.request("QUERY", BFF_API_KEYS, json={"search": {"value": search}})
        assert response.status_code == 200
        result = response.json()
        assert result["recordsTotal"] == 3
        assert result["recordsFiltered"] == len(expected)
        assert [key["name"] for key in result["data"]] == expected


@pytest.mark.asyncio
async def test_api_keys_search_duplicate_names_by_label(async_client: AsyncClient) -> None:
    await create_api_key("Reports", [DEVICE_READ], enabled=True)
    key, _ = await create_api_key("Reports", [DEVICE_READ], enabled=True)

    response = await async_client.request("QUERY", BFF_API_KEYS, json={"search": {"value": f"{key.name} #{key.id}"}})
    assert response.status_code == 200
    result = response.json()
    assert result["recordsTotal"] == 2
    assert result["recordsFiltered"] == 1
    assert [row["id"] for row in result["data"]] == [key.id]


@pytest.mark.asyncio
async def test_api_keys_order_by_last_used(async_client: AsyncClient) -> None:
    for name, day in (("Recent", 2), ("Never", None), ("Older", 1), ("Also recent", 2)):
        key, _ = await create_api_key(name, [DEVICE_READ], enabled=True)
        if day is not None:
            await APIKey.filter(id=key.id).update(last_used_at=datetime(2026, 1, day, tzinfo=timezone.utc))

    for direction, expected in (
        ("desc", ["Recent", "Also recent", "Older", "Never"]),
        ("asc", ["Never", "Older", "Recent", "Also recent"]),
    ):
        response = await async_client.request(
            "QUERY", BFF_API_KEYS, json={"order": [{"name": "last_used_at", "dir": direction}]}
        )
        assert response.status_code == 200
        assert [row["name"] for row in response.json()["data"]] == expected


@pytest.mark.asyncio
async def test_api_keys_multi_column_order_before_paging(async_client: AsyncClient) -> None:
    for name, enabled in (("Z", True), ("A", False), ("B", True), ("C", True), ("Y", True)):
        key, _ = await create_api_key(name, [DEVICE_READ], enabled=enabled)
        if name in ("B", "C"):
            await APIKey.filter(id=key.id).update(last_used_at=datetime(2026, 1, 1, tzinfo=timezone.utc))

    response = await async_client.request(
        "QUERY",
        BFF_API_KEYS,
        json={
            "order": [
                {"name": "enabled", "dir": "asc"},
                {"name": "last_used_at", "dir": "desc"},
                {"name": "name", "dir": "desc"},
            ],
            "start": 1,
            "length": 3,
        },
    )
    assert response.status_code == 200
    assert [row["name"] for row in response.json()["data"]] == ["C", "B", "Z"]


@pytest.mark.asyncio
async def test_stale_api_key_edit_leaves_all_fields_unchanged(async_client: AsyncClient) -> None:
    key, _ = await create_api_key("Reports", [], enabled=True)
    endpoint = f"{BFF_API_KEYS}/{key.id}"
    first = await async_client.patch(endpoint, json={"permissions": [DEVICE_READ], "expected_permissions": []})
    assert first.status_code == 200

    stale = await async_client.patch(
        endpoint,
        json={"name": "Stale", "enabled": False, "permissions": ["goosebit.software.read"], "expected_permissions": []},
    )
    assert stale.status_code == 409
    await key.refresh_from_db()
    assert key.permissions == [DEVICE_READ]
    assert key.name == "Reports"
    assert key.enabled

    retry = await async_client.patch(endpoint, json={"permissions": [], "expected_permissions": [DEVICE_READ]})
    assert retry.status_code == 200
    assert retry.json()["permissions"] == []


@pytest.mark.asyncio
async def test_api_key_bff_management_scopes(async_client: AsyncClient, test_app: Any) -> None:
    await create_user(
        "key-writer", "test", ["goosebit.settings.api_keys.read", "goosebit.settings.api_keys.write", DEVICE_READ]
    )
    await create_user("key-reader", "test", ["goosebit.settings.api_keys.read"])

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        assert (await client.post("/login", data={"username": "key-writer", "password": "test"})).status_code == 200
        assert (await client.get(f"{BFF_API_KEYS}/permissions")).status_code == 200

        created = await client.put(BFF_API_KEYS, json={"name": "Fleet", "permissions": [DEVICE_READ]})
        assert created.status_code == 201
        assert created.headers["cache-control"] == "no-store"
        key_id = created.json()["id"]

        patch = await client.patch(f"{BFF_API_KEYS}/{key_id}", json={"name": "Fleet north"})
        assert patch.status_code == 200
        assert patch.json()["name"] == "Fleet north"
        assert (await client.delete(f"{BFF_API_KEYS}/{key_id}")).status_code == 403
        assert (await async_client.get(PUBLIC_API_KEYS)).json()[0]["name"] == "Fleet north"

        assert (await client.post("/login", data={"username": "key-reader", "password": "test"})).status_code == 200
        assert (await client.get(f"{BFF_API_KEYS}/columns")).status_code == 200
        assert (await client.get(f"{BFF_API_KEYS}/permissions")).status_code == 403
        assert (await client.patch(f"{BFF_API_KEYS}/{key_id}", json={"enabled": False})).status_code == 403

    assert (await async_client.delete(f"{BFF_API_KEYS}/{key_id}")).status_code == 200
    assert (await async_client.get(PUBLIC_API_KEYS)).json() == []
