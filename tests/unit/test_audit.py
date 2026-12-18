from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.auth import create_token
from goosebit.auth.api_keys import create_api_key
from goosebit.db.models import AuditLog
from tests.unit.updater.controller.v1.test_routes import (
    DEVICE_ID,
    _cancel_feedback,
    _feedback,
    _poll,
    _poll_first_time,
    _register,
)

USER = "testing@goosebit.test"
DEVICE_ROUTES = [("PATCH", "/api/v1/devices"), ("PUT", "/api/v1/devices"), ("PATCH", "/ui/bff/devices")]


async def entries() -> list[tuple[str, str | None, str | None]]:
    log = await AuditLog.all().order_by("id")
    assert all(e.source == "user" and e.actor == USER and e.created_at for e in log)
    return [(e.action, e.target, e.detail) for e in log]


async def device_entries(device_id: str) -> list[tuple[str, str | None]]:
    log = await AuditLog.filter(source="device").order_by("id")
    assert all(e.actor == device_id and e.target == device_id for e in log)
    return [(e.action, e.detail) for e in log]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,url", DEVICE_ROUTES)
async def test_device_changes(async_client: AsyncClient, test_data: dict[str, Any], method: str, url: str) -> None:
    device = test_data["device_rollout"]

    for _ in range(2):  # the second, identical request changes nothing and logs nothing
        response = await async_client.request(
            method, url, json={"devices": [device.id], "feed": "beta", "name": "kitchen", "force_update": True}
        )
        assert response.status_code == 200

    assert await entries() == [
        ("device.feed", device.id, "default → beta"),
        ("device.name", device.id, "- → kitchen"),
        ("device.force_update", device.id, "False → True"),
    ]


@pytest.mark.asyncio
async def test_device_update_mode(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    await async_client.patch("/api/v1/devices", json={"devices": [device.id], "software": str(software.id)})
    await async_client.patch("/api/v1/devices", json={"devices": [device.id], "pinned": True})

    assert await entries() == [
        ("device.feed", device.id, "default → -"),
        ("device.update_mode", device.id, f"assigned {software.version}"),
        ("device.update_mode", device.id, "pinned"),
    ]


@pytest.mark.asyncio
async def test_device_auth_token_is_not_logged(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]

    await async_client.patch("/api/v1/devices", json={"devices": [device.id], "auth_token": "s3cret"})

    assert await entries() == [("device.auth_token", device.id, "changed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,url", DEVICE_ROUTES)
async def test_device_change_before_a_failing_one_is_logged(
    async_client: AsyncClient, test_data: dict[str, Any], method: str, url: str
) -> None:
    device = test_data["device_rollout"]

    response = await async_client.request(
        method, url, json={"devices": [device.id], "name": "kitchen", "auth_token": "x" * 33}
    )

    assert response.status_code == 422
    assert await entries() == [("device.name", device.id, "- → kitchen")]


@pytest.mark.asyncio
async def test_device_create(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    for _ in range(2):
        await async_client.put("/api/v1/devices", json={"devices": ["new"], "feed": "beta"})

    assert await entries() == [("device.create", "new", None), ("device.feed", "new", "default → beta")]


@pytest.mark.asyncio
async def test_actor_is_the_bearer_user_when_the_cookie_is_stale(
    async_client: AsyncClient, test_data: dict[str, Any]
) -> None:
    device = test_data["device_rollout"]
    async_client.cookies.clear()
    async_client.cookies.set("session_id", create_token("deleted@goosebit.test"))
    token = create_token(USER)

    response = await async_client.patch(
        "/api/v1/devices",
        json={"devices": [device.id], "name": "kitchen"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert await entries() == [("device.name", device.id, "- → kitchen")]


@pytest.mark.asyncio
async def test_actor_is_the_api_key(async_client: AsyncClient, test_app: Any, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    key, secret = await create_api_key("bot", ["goosebit.device.write"], enabled=True)

    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://test", headers={"Authorization": f"Bearer {secret}"}
    ) as client:
        response = await client.patch("/api/v1/devices", json={"devices": [device.id], "name": "kitchen"})

    assert response.status_code == 200
    log = await AuditLog.all()
    assert [(e.source, e.actor, e.action) for e in log] == [("api_key", f"#{key.id} bot", "device.name")]


@pytest.mark.asyncio
async def test_device_delete(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]

    response = await async_client.request("DELETE", "/ui/bff/devices", json={"devices": [device.id, "missing"]})

    assert response.status_code == 200
    assert await entries() == [("device.delete", device.id, None)]


@pytest.mark.asyncio
async def test_rollouts(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    software = test_data["software_release"]

    response = await async_client.put(
        "/api/v1/rollouts", json={"name": "spring", "feed": "beta", "software_id": software.id}
    )
    rollout_id = response.json()["id"]
    for paused in (True, True, False):  # pausing a paused rollout logs nothing
        await async_client.patch("/api/v1/rollouts", json={"ids": [rollout_id], "paused": paused})
    await async_client.request("DELETE", "/api/v1/rollouts", json={"ids": [rollout_id]})

    target = f"#{rollout_id} spring"
    assert await entries() == [
        ("rollout.create", target, "feed beta, software 1"),
        ("rollout.pause", target, None),
        ("rollout.resume", target, None),
        ("rollout.delete", target, "feed beta, software 1"),
    ]


@pytest.mark.asyncio
async def test_software_delete(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    software = test_data["software_beta"]

    response = await async_client.request("DELETE", "/api/v1/software", json={"software_ids": [software.id]})

    assert response.status_code == 200
    assert await entries() == [("software.delete", software.version, "software")]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["/api/v1/software", "/ui/bff/software"])
async def test_software_replaced_by_url(
    async_client: AsyncClient, httpserver: Any, test_data: dict[str, Any], url: str
) -> None:
    directory = Path(__file__).parent / "api/v1/software"
    software_url = httpserver.url_for("/image.swu")

    for file in ("software-header.swu", "software-header-2.swu"):
        httpserver.clear()
        httpserver.expect_request("/image.swu").respond_with_data((directory / file).read_bytes())
        response = await async_client.put(url, data={"url": software_url})
        assert response.status_code == 200

    assert await entries() == [
        ("software.upload", "8.8.1-11-g8c926e5+188370", software_url),
        ("software.delete", "8.8.1-11-g8c926e5+188370", software_url),
        ("software.upload", "8.8.1-2-g6572c24+193600", software_url),
    ]


@pytest.mark.asyncio
async def test_users(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    name = "new@goosebit.test"

    await async_client.put(
        "/api/v1/settings/users", json={"username": name, "password": "pw", "permissions": ["goosebit.device.read"]}
    )
    # an existing user is left as it is, so nothing is logged
    await async_client.put("/api/v1/settings/users", json={"username": name, "password": "pw", "permissions": ["*"]})
    for enabled in (False, False, True):
        await async_client.patch("/api/v1/settings/users", json={"usernames": [name], "enabled": enabled})
    permissions = ["goosebit.device.read", "goosebit.software.read"]
    for _ in range(2):
        await async_client.patch(f"/api/v1/settings/users/{name}", json={"enabled": False, "permissions": permissions})
    await async_client.request("DELETE", "/api/v1/settings/users", json={"usernames": [name, "missing"]})

    assert await entries() == [
        ("user.create", name, "goosebit.device.read"),
        ("user.disable", name, None),
        ("user.enable", name, None),
        ("user.disable", name, None),
        ("user.permissions", name, "goosebit.device.read → goosebit.device.read, goosebit.software.read"),
        ("user.delete", name, None),
    ]
    assert "pw" not in str(await entries())


@pytest.mark.asyncio
async def test_api_keys(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    url = "/api/v1/settings/api-keys"

    created = await async_client.put(url, json={"name": "bot", "permissions": ["goosebit.device.read"]})
    key_id, secret = created.json()["id"], created.json()["key"]
    await async_client.put(url, json={"name": "off", "permissions": [], "enabled": False})
    for _ in range(2):
        patch = {"name": "release bot", "permissions": ["goosebit.software.read"], "enabled": False}
        await async_client.patch(f"{url}/{key_id}", json=patch)
    for enabled in (True, True):
        await async_client.patch(url, json={"ids": [key_id], "enabled": enabled})
    await async_client.request("DELETE", url, json={"ids": [key_id]})

    key = f"#{key_id} release bot"
    assert await entries() == [
        ("api_key.create", f"#{key_id} bot", "goosebit.device.read"),
        ("api_key.create", f"#{key_id + 1} off", "(disabled)"),
        ("api_key.name", key, "bot → release bot"),
        ("api_key.permissions", key, "goosebit.device.read → goosebit.software.read"),
        ("api_key.disable", key, None),
        ("api_key.enable", key, None),
        ("api_key.delete", key, None),
    ]
    assert secret not in str(await entries())


@pytest.mark.asyncio
async def test_list_and_filter(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    old = await AuditLog.create(source="user", actor="alice", action="device.feed", target="device1", detail="a → b")
    await AuditLog.filter(id=old.id).update(created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    await AuditLog.create(source="user", actor="bob", action="rollout.pause", target="#1 spring")

    response = await async_client.get("/ui/bff/audit?order[0][dir]=desc&order[0][name]=created_at")
    assert response.status_code == 200
    assert [e["actor"] for e in response.json()["data"]] == ["bob", "alice"]

    response = await async_client.get(
        "/ui/bff/audit?columns[0][data]=target&columns[0][name]=target&columns[0][search][value]=DEVICE"
    )
    assert [e["actor"] for e in response.json()["data"]] == ["alice"]
    assert response.json()["recordsTotal"] == 2
    assert response.json()["recordsFiltered"] == 1

    response = await async_client.get("/ui/bff/audit?search[value]=spring")
    assert [e["actor"] for e in response.json()["data"]] == ["bob"]


@pytest.mark.asyncio
async def test_api(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    old = await AuditLog.create(source="user", actor="alice", action="device.name", target="device-1")
    await AuditLog.filter(id=old.id).update(created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    await AuditLog.create(source="device", actor="device-1", action="device.update_started", target="device-1")
    await AuditLog.create(source="user", actor="bob", action="software.upload", target="device-1")

    async def actors(query: str = "") -> list[str]:
        response = await async_client.get(f"/api/v1/audit{query}")
        assert response.status_code == 200
        return [e["actor"] for e in response.json()["audit"]]

    assert await actors() == ["bob", "device-1", "alice"]
    assert await actors("?limit=1") == ["bob"]
    assert await actors("?device=device-1") == ["device-1", "alice"]
    assert await actors("?device=device-1&since=2026-06-01T00:00:00Z") == ["device-1"]
    assert (await async_client.get("/api/v1/audit?limit=1001")).status_code == 422
    assert "/api/v1/audit" in (await async_client.get("/openapi.json")).json()["paths"]


@pytest.mark.asyncio
async def test_needs_permission(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.post("/login", data={"username": "read_only@goosebit.test", "password": "testread"})
    async_client.cookies.set("session_id", response.json()["access_token"])

    assert (await async_client.get("/ui/bff/audit")).status_code == 403
    assert (await async_client.get("/api/v1/audit")).status_code == 403
    assert (await async_client.get("/ui/bff/audit/columns")).status_code == 403
    assert (await async_client.get("/ui/bff/devices")).status_code == 200


@pytest.mark.asyncio
async def test_device_registration(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    config_url = await _poll_first_time(async_client)
    for _ in range(2):  # the same data again changes nothing
        await _register(async_client, config_url)

    assert await device_entries(DEVICE_ID) == [
        ("device.registered", "smart-gateway-mt7688 default, software 8.8.1-12-g302f635+189128")
    ]

    data = {"hw_boardname": "smart-gateway-mt7688", "hw_revision": "2", "sw_version": "9.0"}
    await async_client.put(config_url, json={"id": "", "data": data})

    assert (await device_entries(DEVICE_ID))[1:] == [
        ("device.hardware", "smart-gateway-mt7688 default → smart-gateway-mt7688 2"),
        ("device.sw_version", "8.8.1-12-g302f635+189128 → 9.0"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result,action,counts", [("success", "update_finished", (1, 0)), ("failure", "update_failed", (0, 1))]
)
async def test_device_update(
    async_client: AsyncClient, test_data: dict[str, Any], result: str, action: str, counts: tuple[int, int]
) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    await _poll(async_client, device.id, software)
    for _ in range(2):  # a device reports progress many times, and may repeat its result
        await _feedback(async_client, device.id, software, "none", "proceeding")
    for _ in range(2):
        await _feedback(async_client, device.id, software, result, "closed")

    detail = f"- → {software.version}" if result == "success" else software.version
    assert await device_entries(device.id) == [
        ("device.update_started", software.version),
        (f"device.{action}", detail),
    ]
    await rollout.refresh_from_db()
    assert (rollout.success_count, rollout.failure_count) == counts


@pytest.mark.asyncio
async def test_device_update_canceled(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    for _ in range(2):  # a repeated acknowledgement is ignored
        await _cancel_feedback(async_client, device.id, 0)

    assert await device_entries(device.id) == [
        ("device.update_started", software.version),
        ("device.update_canceled", None),
    ]


@pytest.mark.asyncio
async def test_history_of_one_device(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    await AuditLog.create(source="user", actor="alice", action="device.name", target="device-1")
    await AuditLog.create(source="device", actor="device-1", action="device.update_started", target="device-1")
    await AuditLog.create(source="device", actor="device-10", action="device.update_started", target="device-10")
    # a device ID may equal a username or a software version
    await AuditLog.create(source="user", actor="bob", action="software.upload", target="device-1")

    for method in ("GET", "QUERY"):
        response = await async_client.request(method, "/ui/bff/audit?device=device-1", json={})
        assert sorted(e["actor"] for e in response.json()["data"]) == ["alice", "device-1"]
