import time
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Dict
from unittest.mock import AsyncMock, patch

import pytest
from httpx2 import AsyncClient

from goosebit.db.models import Device, Hardware, Rollout, Software, UpdateStateEnum
from goosebit.device_manager import DeviceManager, get_device
from goosebit.settings import config

DEVICE_ID = "221326d9-7873-418e-960c-c074026a3b7c"


async def _api_device_update(
    async_client: AsyncClient, device: Device, update_attribute: str, update_value: Any
) -> None:
    response = await async_client.patch(
        "/ui/bff/devices",
        json={"devices": [f"{device.id}"], update_attribute: update_value},
    )
    assert response.status_code == 200


async def _api_device_get(async_client: AsyncClient, dev_id: str) -> Dict[str, Any]:
    response = await async_client.get("/api/v1/devices")
    assert response.status_code == 200
    devices = response.json()["devices"]
    return next(d for d in devices if d["id"] == dev_id)


async def _api_rollout_create(async_client: AsyncClient, feed: str, software: Software, paused: bool) -> None:
    response = await async_client.put(
        "/api/v1/rollouts",
        json={"name": "", "feed": feed, "software_id": software.id},
    )
    assert response.status_code == 200
    rollout_id = response.json()["id"]

    response = await async_client.patch(
        "/api/v1/rollouts",
        json={"ids": [rollout_id], "paused": paused},
    )
    assert response.status_code == 200


async def _api_rollouts_get(async_client: AsyncClient) -> Any:
    response = await async_client.get("/api/v1/rollouts")
    assert response.status_code == 200
    return response.json()


async def _poll_first_time(async_client: AsyncClient) -> str:
    response = await async_client.get(f"/DEFAULT/controller/v1/{DEVICE_ID}")
    assert response.status_code == 200
    data = response.json()
    assert "config" in data
    assert data["config"]["polling"]["sleep"] == "00:00:10"
    assert "_links" in data
    config_url: str = data["_links"]["configData"]["href"]
    assert config_url == f"http://test/DEFAULT/controller/v1/{DEVICE_ID}/configData"
    return config_url


async def _register(async_client: AsyncClient, config_url: str) -> None:
    # register device
    response = await async_client.put(
        config_url,
        json={
            "id": "",
            "status": {
                "result": {"finished": "success"},
                "execution": "closed",
                "details": [""],
            },
            "data": {
                "hw_boardname": "smart-gateway-mt7688",
                "sw_version": "8.8.1-12-g302f635+189128",
            },
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"]
    assert data["message"] == "Updated swupdate data."


async def _poll(
    async_client: AsyncClient, device_id: str, software: Software | None, expect_update: bool = True
) -> str | None:
    response = await async_client.get(f"/DEFAULT/controller/v1/{device_id}")

    assert response.status_code == 200
    data = response.json()
    if expect_update:
        assert data["config"]["polling"]["sleep"] == config.poll_time
        assert "deploymentBase" in data["_links"], "expected update, but none available"
        deployment_base: str = data["_links"]["deploymentBase"]["href"]
        assert software is not None
        assert deployment_base == f"http://test/DEFAULT/controller/v1/{device_id}/deploymentBase/{software.id}"
        return deployment_base
    else:
        assert data["config"]["polling"]["sleep"] == config.poll_time
        assert data["_links"] == {}
        return None


async def _retrieve_software_url(
    async_client: AsyncClient, device_id: str, deployment_base: str, software: Software
) -> str:
    response = await async_client.get(deployment_base)
    assert response.status_code == 200
    data = response.json()
    assert data["deployment"]["download"] == "forced"
    assert data["deployment"]["update"] == "forced"
    assert data["id"] == str(software.id)
    assert (
        data["deployment"]["chunks"][0]["artifacts"][0]["_links"]["download"]["href"]
        == f"http://test/DEFAULT/controller/v1/{device_id}/download"
    )
    assert data["deployment"]["chunks"][0]["artifacts"][0]["hashes"]["sha1"] == software.hash
    assert data["deployment"]["chunks"][0]["artifacts"][0]["size"] == software.size

    download_url: str = data["deployment"]["chunks"][0]["artifacts"][0]["_links"]["download"]["href"]
    return download_url


async def _feedback(
    async_client: AsyncClient, device_id: str, software: Software, finished: str, execution: str, details: str = ""
) -> None:
    response = await async_client.post(
        f"/DEFAULT/controller/v1/{device_id}/deploymentBase/{software.id}/feedback",
        json={
            "id": software.id,
            "status": {
                "result": {"finished": finished},
                "execution": execution,
                "details": [details],
            },
        },
    )
    assert response.status_code == 200


async def _cancel_feedback(async_client: AsyncClient, device_id: str, action_id: int) -> None:
    # what swupdate sends to acknowledge a cancel
    response = await async_client.post(
        f"/DEFAULT/controller/v1/{device_id}/cancelAction/{action_id}/feedback",
        json={
            "id": action_id,
            "status": {
                "result": {"finished": "success"},
                "execution": "closed",
                "details": ["cancellation acknowledged."],
            },
        },
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_register_device(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    config_url = await _poll_first_time(async_client)

    await _register(async_client, config_url)

    await _poll(async_client, DEVICE_ID, None, False)

    device_api = await _api_device_get(async_client, DEVICE_ID)
    assert device_api["last_state"] == "Registered"
    assert device_api["sw_version"] == "8.8.1-12-g302f635+189128"
    assert device_api["hardware"]["model"] == "smart-gateway-mt7688"
    assert device_api["hardware"]["revision"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize("result,counts", [("success", (1, 0)), ("failure", (0, 1))])
async def test_rollout_repeated_feedback_counts_once(
    async_client: AsyncClient, test_data: Dict[str, Any], result: str, counts: tuple[int, int]
) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    for _ in range(2):
        await _feedback(async_client, device.id, software, result, "closed")

    await rollout.refresh_from_db()
    assert (rollout.success_count, rollout.failure_count) == counts


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_software", [False, True])
async def test_rollout_full(async_client: AsyncClient, test_data: Dict[str, Any], delete_software: bool) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    deployment_base = await _poll(async_client, device.id, software)
    assert deployment_base is not None

    await _retrieve_software_url(async_client, device.id, deployment_base, software)

    # confirm installation start (in reality: several of similar posts)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"

    # edge case: remove software during update
    if delete_software:
        await Software.delete(software)

    # report finished installation
    await _feedback(async_client, device.id, software, "success", "closed")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Finished"

    if not delete_software:
        assert device_api["sw_version"] == software.version

        await rollout.refresh_from_db()
        rollouts = await _api_rollouts_get(async_client)
        assert rollouts["rollouts"][0]["success_count"] == 1
        assert rollouts["rollouts"][0]["failure_count"] == 0


@pytest.mark.asyncio
async def test_rollout_signalling_download_failure(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    deployment_base = await _poll(async_client, device.id, software)
    assert deployment_base is not None

    software_url = await _retrieve_software_url(async_client, device.id, deployment_base, software)

    # confirm installation start (in reality: several of similar posts)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"

    # HEAD /api/v1/download/1 HTTP/1.1 (reason not clear)
    response = await async_client.head(software_url)
    assert response.status_code == 200
    assert response.headers["Content-Length"] == "1200"

    # GET /api/v1/download/1 HTTP/1.1
    response = await async_client.get(software_url)
    assert response.status_code == 200

    # report failure
    await _feedback(async_client, device.id, software, "failure", "closed")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Error"


@pytest.mark.asyncio
async def test_rollout_selection(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    await _api_device_update(async_client, device, "feed", "qa")

    software_beta = test_data["software_beta"]
    software_rc = test_data["software_rc"]
    software_release = test_data["software_release"]

    await _poll(async_client, device.id, None, False)

    await _api_rollout_create(async_client, "qa", software_beta, False)
    await _poll(async_client, device.id, software_beta)

    await _api_rollout_create(async_client, "live", software_rc, False)
    await _poll(async_client, device.id, software_beta)

    await _api_rollout_create(async_client, "qa", software_release, True)
    await _poll(async_client, device.id, software_beta)

    await _api_rollout_create(async_client, "qa", software_release, False)
    await _poll(async_client, device.id, software_release)


@pytest.mark.asyncio
async def test_latest(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    await _api_device_update(async_client, device, "software", "latest")

    deployment_base = await _poll(async_client, device.id, software)
    assert deployment_base is not None

    await _retrieve_software_url(async_client, device.id, deployment_base, software)

    # confirm installation start (in reality: several of similar posts)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"

    # report finished installation
    await _feedback(async_client, device.id, software, "success", "closed")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Finished"
    assert device_api["sw_version"] == software.version


@pytest.mark.asyncio
async def test_latest_with_no_software_available(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]

    await _api_device_update(async_client, device, "software", "latest")

    fake_hardware = await Hardware.create(model="does-not-exist", revision="default")
    device.hardware_id = fake_hardware.id
    await device.save()

    await _poll(async_client, device.id, None, False)


@pytest.mark.asyncio
async def test_pinned(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]

    await _api_device_update(async_client, device, "pinned", True)

    await _poll(async_client, device.id, None, False)


@pytest.mark.asyncio
async def test_up_to_date(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    await _api_device_update(async_client, device, "software", "latest")

    device = await get_device(dev_id=device.id)
    await DeviceManager.update_sw_version(device, software.version)

    await _poll(async_client, device.id, None, False)


async def _assert_log_lines(async_client: AsyncClient, device: Device, expected_line_count: int) -> None:
    response = await async_client.get(f"/ui/bff/devices/{device.id}/log")
    assert response.status_code == 200

    log = response.json()["log"]
    # a claim resets last_log to "" (previously NULL until first feedback)
    if not log:
        assert expected_line_count == 0
    else:
        actual_line_count = log.count("\n")
        if not log.endswith("\n"):
            actual_line_count += 1

        assert actual_line_count == expected_line_count


@pytest.mark.asyncio
async def test_update_logs_and_progress(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    await _api_device_update(async_client, device, "software", "latest")

    deployment_base = await _poll(async_client, device.id, software)
    assert deployment_base is not None
    await _assert_log_lines(async_client, device, 0)

    await _retrieve_software_url(async_client, device.id, deployment_base, software)

    # confirm installation start (in reality: several of similar posts)
    with patch("goosebit.device_manager.datetime") as mock_datetime:
        mock_datetime.now.return_value = datetime(2026, 10, 21, 13, 2, 11, tzinfo=UTC)
        await _feedback(async_client, device.id, software, "none", "proceeding", "Downloaded 7%")
    log = (await async_client.get(f"/ui/bff/devices/{device.id}/log")).json()["log"]
    assert log == "[2026-10-21T13:02:11+00:00] Downloaded 7%\n"
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"
    assert device_api["progress"] == 7

    await _feedback(async_client, device.id, software, "none", "proceeding", "Installing Update Chunk Artifacts.")
    await _assert_log_lines(async_client, device, 2)

    # report finished installation
    await _feedback(async_client, device.id, software, "success", "closed")
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["progress"] == 100
    assert device_api["last_state"] == "Finished"
    assert device_api["sw_version"] == software.version

    await _assert_log_lines(async_client, device, 3)

    # fake installation start confirmation to check clearing of logs
    await _feedback(async_client, device.id, software, "none", "proceeding", "Downloaded 1%")
    await _assert_log_lines(async_client, device, 1)


@pytest.mark.asyncio
async def test_concurrent_update_cap(
    async_client: AsyncClient, test_data: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "max_concurrent_updates", 1)

    device1 = test_data["device_rollout"]
    device2 = test_data["device_assigned"]
    software = test_data["software_release"]

    # first device claims the only slot (reserved at hand-out, before the install starts)
    await _poll(async_client, device1.id, software)
    device_api = await _api_device_get(async_client, device1.id)
    assert device_api["last_state"] == "Reserved"

    # cap exhausted: no link for the second device
    await _poll(async_client, device2.id, software, expect_update=False)

    # the reserved device keeps receiving its link on subsequent polls
    await _poll(async_client, device1.id, software)

    # first device finishes, freeing the slot
    await _feedback(async_client, device1.id, software, "success", "closed")

    # second device now gets the link
    await _poll(async_client, device2.id, software)


@pytest.mark.asyncio
async def test_running_device_keeps_slot_when_cap_exhausted(
    async_client: AsyncClient, test_data: Dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "max_concurrent_updates", 1)

    device1 = test_data["device_rollout"]
    device2 = test_data["device_assigned"]
    software = test_data["software_release"]

    # device1 already occupies the single slot
    device1 = await get_device(dev_id=device1.id)
    await DeviceManager.update_device_state(device1, UpdateStateEnum.RUNNING)

    # cap is exhausted for a fresh claim
    await _poll(async_client, device2.id, software, expect_update=False)

    # running device keeps receiving the link
    await _poll(async_client, device1.id, software)


@pytest.mark.asyncio
async def test_claim_reserves_and_proceeding_resets(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]

    # stale bookkeeping from a previous update
    device.last_log = "stale log entry\n"
    device.progress = 50
    await device.save(update_fields=["last_log", "progress"])

    # claiming only reserves the slot; bookkeeping is left untouched until the install starts
    await _poll(async_client, device.id, software)
    await device.refresh_from_db()
    assert device.last_state == UpdateStateEnum.RESERVED
    assert device.last_log == "stale log entry\n"
    assert device.progress == 50

    # first proceeding feedback promotes to running and resets the stale bookkeeping
    await _feedback(async_client, device.id, software, "none", "proceeding")
    await device.refresh_from_db()
    assert device.last_state == UpdateStateEnum.RUNNING
    assert "stale log entry" not in (device.last_log or "")
    assert device.progress == 0


@pytest.mark.asyncio
async def test_rollout_paused_during_update_cancels(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")

    response = await async_client.patch("/api/v1/rollouts", json={"ids": [rollout.id], "paused": True})
    assert response.status_code == 200

    # device is asked to cancel instead of losing its update
    response = await async_client.get(f"/DEFAULT/controller/v1/{device.id}")
    cancel_url = response.json()["_links"]["cancelAction"]["href"]
    assert cancel_url == f"http://test/DEFAULT/controller/v1/{device.id}/cancelAction/0"

    response = await async_client.get(cancel_url)
    assert response.status_code == 200
    assert response.json() == {"id": "0", "cancelAction": {"stopId": "0"}}

    await _cancel_feedback(async_client, device.id, 0)
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Canceled"

    # slot is released: no more cancel links, and the update comes back once resumed
    await _poll(async_client, device.id, None, expect_update=False)
    response = await async_client.patch("/api/v1/rollouts", json={"ids": [rollout.id], "paused": False})
    assert response.status_code == 200
    await _poll(async_client, device.id, software)


@pytest.mark.asyncio
async def test_rollout_paused_with_older_rollout_cancels(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_rc"]

    # device already runs the default rollout's software, a newer rollout brings rc
    device.sw_version = test_data["software_release"].version
    await device.save(update_fields=["sw_version"])
    rollout = await Rollout.create(software_id=software.id)

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")

    response = await async_client.patch("/api/v1/rollouts", json={"ids": [rollout.id], "paused": True})
    assert response.status_code == 200

    # fallback to the older rollout has nothing to install, so the device is asked to cancel
    response = await async_client.get(f"/DEFAULT/controller/v1/{device.id}")
    assert response.json()["_links"] == {
        "cancelAction": {"href": f"http://test/DEFAULT/controller/v1/{device.id}/cancelAction/0"}
    }


@pytest.mark.asyncio
async def test_cancel_feedback_without_update_is_ignored(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = await get_device(dev_id=test_data["device_rollout"].id)
    await DeviceManager.update_device_state(device, UpdateStateEnum.ERROR)

    await _cancel_feedback(async_client, device.id, 0)

    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Error"


@pytest.mark.asyncio
async def test_rollout_resumed_after_cancel_skips_installed_version(
    async_client: AsyncClient, test_data: Dict[str, Any]
) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding", "All Chunks Installed.")

    # paused while the device reboots into the new version: swupdate acks the cancel instead of confirming
    response = await async_client.patch("/api/v1/rollouts", json={"ids": [rollout.id], "paused": True})
    assert response.status_code == 200
    await _cancel_feedback(async_client, device.id, 0)

    # swupdate sends configData on every startup, reporting the version it now runs
    response = await async_client.put(
        f"/DEFAULT/controller/v1/{device.id}/configData", json={"data": {"sw_version": software.version}}
    )
    assert response.status_code == 200

    # resuming doesn't hand out the already running version again
    response = await async_client.patch("/api/v1/rollouts", json={"ids": [rollout.id], "paused": False})
    assert response.status_code == 200
    await _poll(async_client, device.id, None, expect_update=False)


@pytest.mark.asyncio
async def test_running_device_times_out_without_contact(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")

    # still within the default timeout of 600 seconds
    await Device.filter(id=device.id).update(last_seen=round(time.time()) - 9 * 60)
    await DeviceManager.timeout_stale_updates()
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"

    await Device.filter(id=device.id).update(last_seen=round(time.time()) - 11 * 60)
    await DeviceManager.timeout_stale_updates()
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Timeout"

    # cached copy carries the new state and the log entry
    cached = await get_device(dev_id=device.id)
    assert cached.last_state == UpdateStateEnum.TIMEOUT
    assert "Update timed out after 600 seconds without contact" in cached.last_log

    await rollout.refresh_from_db()
    assert rollout.failure_count == 1

    # a second check does not count the same timeout again
    await DeviceManager.timeout_stale_updates()
    await rollout.refresh_from_db()
    assert rollout.failure_count == 1

    # the update is offered again once the device comes back
    await _poll(async_client, device.id, software)


@pytest.mark.asyncio
async def test_timeout_is_taken_from_software(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    await Software.filter(id=software.id).update(update_timeout=300)

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")

    await Device.filter(id=device.id).update(last_seen=round(time.time()) - 6 * 60)
    await DeviceManager.timeout_stale_updates()

    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Timeout"


@pytest.mark.asyncio
async def test_rollout_pauses_when_too_many_devices_time_out(
    async_client: AsyncClient, test_data: Dict[str, Any]
) -> None:
    device1 = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]
    device3 = await Device.create(id="device3", last_state=UpdateStateEnum.REGISTERED, hardware=device1.hardware)
    stale = round(time.time()) - 61 * 60
    await Rollout.filter(id=rollout.id).update(max_timeouts=1, created_at=datetime.fromtimestamp(stale - 60, UTC))

    await _poll(async_client, device1.id, software)
    await _feedback(async_client, device1.id, software, "none", "proceeding")
    await Device.filter(id=device1.id).update(last_seen=stale)
    await DeviceManager.timeout_stale_updates()

    # one timed out device is still tolerated
    await rollout.refresh_from_db()
    assert rollout.paused is False

    await _poll(async_client, device3.id, software)
    await _feedback(async_client, device3.id, software, "none", "proceeding")
    await Device.filter(id=device3.id).update(last_seen=stale)
    await DeviceManager.timeout_stale_updates()

    await rollout.refresh_from_db()
    assert rollout.paused is True
    assert rollout.failure_count == 2
    await _poll(async_client, device1.id, None, expect_update=False)


@pytest.mark.asyncio
async def test_rollout_ignores_timeouts_from_before_its_creation(
    async_client: AsyncClient, test_data: Dict[str, Any]
) -> None:
    device1 = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]
    stale = round(time.time()) - 61 * 60
    await Rollout.filter(id=rollout.id).update(max_timeouts=0, created_at=datetime.fromtimestamp(stale - 60, UTC))
    # left over from an earlier rollout on the same feed
    await Device.create(
        id="device3",
        last_state=UpdateStateEnum.TIMEOUT,
        hardware=device1.hardware,
        last_seen=stale - 3600,
        running_software=software,
    )
    device4 = await Device.create(
        id="device4",
        last_state=UpdateStateEnum.RUNNING,
        hardware=device1.hardware,
        last_seen=stale,
        running_software=software,
    )

    # only device4 counts, and that already exceeds max_timeouts=0
    await DeviceManager.timeout_stale_updates()
    await device4.refresh_from_db()
    assert device4.last_state == UpdateStateEnum.TIMEOUT
    await rollout.refresh_from_db()
    assert rollout.paused is True


@pytest.mark.asyncio
async def test_rollout_without_max_timeouts_is_not_paused(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device1 = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]
    stale = round(time.time()) - 61 * 60
    await Rollout.filter(id=rollout.id).update(created_at=datetime.fromtimestamp(stale - 60, UTC))
    await Device.filter(id=device1.id).update(
        last_state=UpdateStateEnum.RUNNING, last_seen=stale, running_software_id=software.id
    )

    await DeviceManager.timeout_stale_updates()
    await rollout.refresh_from_db()
    assert rollout.failure_count == 1
    assert rollout.paused is False


@pytest.mark.asyncio
async def test_rollout_max_timeouts_api(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    software = test_data["software_release"]
    response = await async_client.put(
        "/api/v1/rollouts", json={"name": "limited", "feed": "other", "software_id": software.id, "max_timeouts": 3}
    )
    assert response.status_code == 200

    rollouts = (await _api_rollouts_get(async_client))["rollouts"]
    assert {r["name"]: r["max_timeouts"] for r in rollouts} == {None: None, "limited": 3}

    response = await async_client.put(
        "/api/v1/rollouts", json={"name": "x", "feed": "other", "software_id": software.id, "max_timeouts": -1}
    )
    assert response.status_code == 422

    response = await async_client.get("/ui/bff/rollouts/columns")
    assert any(column["data"] == "max_timeouts" for column in response.json()["columns"])


@pytest.mark.asyncio
async def test_timeout_of_running_update_survives_paused_rollout(
    async_client: AsyncClient, test_data: Dict[str, Any]
) -> None:
    device = test_data["device_rollout"]
    software = test_data["software_release"]
    rollout = test_data["rollout_default"]
    await Software.filter(id=software.id).update(update_timeout=3600)

    await _poll(async_client, device.id, software)
    await _feedback(async_client, device.id, software, "none", "proceeding")
    await Rollout.filter(id=rollout.id).update(paused=True)

    # the timeout of the software being installed still applies, not the default of 600 seconds
    await Device.filter(id=device.id).update(last_seen=round(time.time()) - 11 * 60)
    await DeviceManager.timeout_stale_updates()
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Running"

    # and the timeout is still counted for the paused rollout
    await Device.filter(id=device.id).update(last_seen=round(time.time()) - 61 * 60)
    await DeviceManager.timeout_stale_updates()
    device_api = await _api_device_get(async_client, device.id)
    assert device_api["last_state"] == "Timeout"
    await rollout.refresh_from_db()
    assert rollout.failure_count == 1


@pytest.mark.asyncio
async def test_rollout_counts_only_its_own_timeouts(async_client: AsyncClient, test_data: Dict[str, Any]) -> None:
    device1 = test_data["device_rollout"]
    software_old = test_data["software_release"]
    software_new = test_data["software_rc"]
    rollout_old = test_data["rollout_default"]
    stale = round(time.time()) - 61 * 60
    await Rollout.filter(id=rollout_old.id).update(max_timeouts=1, created_at=datetime.fromtimestamp(stale - 60, UTC))
    # same feed and compatible with the same hardware
    rollout_new = await Rollout.create(software_id=software_new.id)

    # timed out while installing the software of the newer rollout
    await Device.create(
        id="device3",
        last_state=UpdateStateEnum.TIMEOUT,
        hardware=device1.hardware,
        last_seen=stale,
        running_software=software_new,
    )
    # still installing the software of the older rollout
    await Device.create(
        id="device4",
        last_state=UpdateStateEnum.RUNNING,
        hardware=device1.hardware,
        last_seen=stale,
        running_software=software_old,
    )

    await DeviceManager.timeout_stale_updates()

    await rollout_old.refresh_from_db()
    assert rollout_old.failure_count == 1
    assert rollout_old.paused is False
    await rollout_new.refresh_from_db()
    assert rollout_new.failure_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "range_header, status, content_range, offset",
    [
        (None, 200, None, 0),
        ("bytes=5-", 206, "bytes 5-11/12", 5),
        ("bytes=0-3", 200, None, 0),  # only the open-ended ranges swupdate resumes with are honoured
        ("bytes=12-", 416, "bytes */12", None),
    ],
)
async def test_streamed_download_resumes_range(
    async_client: AsyncClient,
    test_data: Dict[str, Any],
    range_header: str | None,
    status: int,
    content_range: str | None,
    offset: int | None,
) -> None:
    image = b"swupdate-img"
    software = test_data["software_release"]
    software.uri = "s3://bucket/firmware.swu"
    software.size = len(image)
    await software.save()

    async def stream(uri: str, start: int = 0) -> AsyncIterator[bytes]:
        yield image[start:]

    with patch("goosebit.updater.controller.v1.routes.storage") as storage:
        storage.get_download_url = AsyncMock(side_effect=ValueError)
        storage.get_file_stream = stream
        response = await async_client.get(
            f"/DEFAULT/controller/v1/{test_data['device_assigned'].id}/download",
            headers={"Range": range_header} if range_header else {},
        )

    assert response.status_code == status
    assert response.headers.get("Content-Range") == content_range
    if offset is not None:
        assert response.content == image[offset:]
