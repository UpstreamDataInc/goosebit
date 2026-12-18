import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Generator
from unittest.mock import patch

import boto3
import httpx2
import pytest
from botocore.exceptions import ClientError

from goosebit.storage.s3 import RANGE_REQUEST_SIZE, S3StorageBackend
from tests.e2e.utils import auth_token, compose_down, compose_up_build, wait_for_service

BASE_URL = os.getenv("E2E_BASE_URL", "http://localhost:60053")
S3_URL = os.getenv("E2E_S3_URL", os.getenv("E2E_MINIO_URL", "http://localhost:9000"))
S3_BUCKET = os.getenv("E2E_S3_BUCKET", os.getenv("E2E_MINIO_BUCKET", "goosebit"))
S3_ACCESS_KEY = os.getenv("E2E_S3_ACCESS_KEY", os.getenv("E2E_MINIO_ACCESS_KEY", "test"))
S3_SECRET_KEY = os.getenv("E2E_S3_SECRET_KEY", os.getenv("E2E_MINIO_SECRET_KEY", "test"))

COMPOSE_FILE = Path(__file__).resolve().parents[1].joinpath("docker-compose.yml")


def _compose_up_build() -> None:
    compose_up_build(COMPOSE_FILE)


def _compose_down() -> None:
    compose_down(COMPOSE_FILE, remove_orphans=True)


@pytest.fixture(scope="module", autouse=True)
def compose_lifecycle() -> Generator[None, None, None]:
    # Ensure a clean slate for this module, then bring up compose
    try:
        _compose_down()
    except Exception as e:  # noqa: BLE001
        print("pre-clean compose down ignored:", e, file=sys.stderr)
    _compose_up_build()
    try:
        yield
    finally:
        # Always tear down at the end of module
        try:
            _compose_down()
        except Exception as e:  # noqa: BLE001
            print("compose down failed:", e, file=sys.stderr)


@pytest.fixture(scope="module")
def ensure_services_ready(compose_lifecycle: Generator[None, None, None]) -> bool:
    # Wait for services once per module
    ok, err = wait_for_service(f"{BASE_URL}/docs", timeout_seconds=180)
    assert ok, f"goosebit not ready: {err}"
    ok, err = wait_for_service(f"{S3_URL}/moto-api/", timeout_seconds=180)
    assert ok, f"S3 test server not ready: {err}"
    ensure_s3_bucket()
    return True


def ensure_s3_bucket() -> None:
    s3 = boto3.resource(
        "s3",
        endpoint_url=S3_URL,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name="us-east-1",
    )

    bucket = s3.Bucket(S3_BUCKET)
    try:
        s3.meta.client.head_bucket(Bucket=S3_BUCKET)
        print(f"S3 bucket '{S3_BUCKET}' exists")
    except ClientError:
        print(f"\nCreating S3 bucket '{S3_BUCKET}'...\n")
        bucket.create()


# ---------------------
# Software helpers
# ---------------------


def _ensure_artifact(client: httpx2.Client, token: str) -> tuple[dict[str, Any], str]:
    """Ensure a software artifact exists (upload if needed). Return the chosen software dict and its version."""
    list_resp = client.get("/api/v1/software", headers={"Authorization": f"Bearer {token}"})
    assert list_resp.status_code == 200
    items = list_resp.json().get("software", [])

    if not items:
        # Upload artifact
        swu_path = Path(__file__).resolve().parents[1] / "update.swu"
        assert swu_path.exists(), f"Missing test artifact: {swu_path}"
        with swu_path.open("rb") as f:
            files = {"file": (swu_path.name, f, "application/octet-stream")}
            up_resp = client.put("/api/v1/software", files=files, headers={"Authorization": f"Bearer {token}"})
        assert up_resp.status_code == 200, up_resp.text
        uploaded_id = up_resp.json()["id"]
        # Re-fetch to get version
        list_resp = client.get("/api/v1/software", headers={"Authorization": f"Bearer {token}"})
        items = list_resp.json()["software"]
        sw = next(x for x in items if x["id"] == uploaded_id)
    else:
        sw = items[-1]

    sw_version = sw["version"]
    return sw, sw_version


def _ensure_artifact_and_rollout(
    client: httpx2.Client, token: str, feed: str = "default"
) -> tuple[dict[str, Any], str]:
    """Ensure an artifact exists and create a rollout targeting the given feed.
    Returns the software dict and its version.
    """
    sw, version = _ensure_artifact(client, token)
    ro_resp = client.put(
        "/api/v1/rollouts",
        json={"name": f"e2e {version}", "feed": feed, "software_id": sw["id"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ro_resp.status_code == 200, ro_resp.text
    ro_id = ro_resp.json().get("id")
    assert isinstance(ro_id, int), f"Invalid rollout id: {ro_resp.text}"
    return sw, version


def test_e2e_smoke_setup_login_and_basic_routes(ensure_services_ready: bool) -> None:
    with httpx2.Client(base_url=BASE_URL, follow_redirects=True, timeout=20.0) as client:
        token = auth_token(client)

        # Protected API
        api_resp = client.get("/api/v1/devices", headers={"Authorization": f"Bearer {token}"})
        assert api_resp.status_code == 200, api_resp.text

        # UI page via session cookie
        client.cookies.set("session_id", token)
        ui_resp = client.get("/ui/devices")
        assert ui_resp.status_code == 200, f"Expected 200 rendering devices UI, got {ui_resp.status_code}"
        assert "Devices" in ui_resp.text or "Edit Devices" in ui_resp.text

        # Root path renders while authenticated
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "gooseBit" in root_resp.text or "Devices" in root_resp.text


def test_e2e_artifact_upload_and_s3_presence(ensure_services_ready: bool) -> None:
    with httpx2.Client(base_url=BASE_URL, follow_redirects=True, timeout=20.0) as client:
        token = auth_token(client)
        sw, _ = _ensure_artifact(client, token)

        # Verify artifact presence in S3 when applicable
        sw_name = sw.get("name")
        sw_hash = sw.get("hash")
        if sw_name and isinstance(sw_name, str) and sw_name.startswith(f"s3://{S3_BUCKET}/"):
            key = sw_name.replace(f"s3://{S3_BUCKET}/", "")
            assert sw_hash and sw_hash in key, f"Expected object key to include hash {sw_hash}, got {key}"
            s3c = boto3.client(
                "s3",
                endpoint_url=S3_URL,
                aws_access_key_id=S3_ACCESS_KEY,
                aws_secret_access_key=S3_SECRET_KEY,
            )
            deadline_s3 = time.time() + 30
            last_exc = None
            while time.time() < deadline_s3:
                try:
                    s3c.head_object(Bucket=S3_BUCKET, Key=key)
                    break
                except ClientError as e:
                    last_exc = e
                    time.sleep(1.0)
            else:
                raise AssertionError(f"Object not found in S3 bucket={S3_BUCKET}, key={key}: {last_exc}")


def test_e2e_device_update_rollout_to_version(ensure_services_ready: bool) -> None:
    # Sanity: service docs should be reachable
    ok, err = wait_for_service(f"{BASE_URL}/docs", timeout_seconds=180)
    assert ok, f"Service not ready: {err}"

    with httpx2.Client(base_url=BASE_URL, follow_redirects=True, timeout=20.0) as client:
        token = auth_token(client)

        # Ensure we have an artifact and rollout prepared
        _, target_version = _ensure_artifact_and_rollout(client, token)

        # Poll until a device registers (created by e2e/swupdate container)
        deadline = time.time() + 60
        dev_id = None
        initial_version = None
        while time.time() < deadline and dev_id is None:
            devices = client.get("/api/v1/devices", headers={"Authorization": f"Bearer {token}"})
            assert devices.status_code == 200
            body = devices.json()
            devs = body.get("devices", [])
            if devs:
                # Pick the most recently seen device
                dev = sorted(devs, key=lambda d: d.get("last_seen") or 0, reverse=True)[0]
                dev_id = dev["id"]
                initial_version = dev.get("sw_version")
                break
            time.sleep(3.0)
        assert dev_id, "No device registered with the update server in time"

        # Now wait until the device reports the new version and finished state
        finished = False
        observed_version = None
        while time.time() < deadline:
            d = client.get(f"/api/v1/devices/{dev_id}", headers={"Authorization": f"Bearer {token}"})
            assert d.status_code == 200
            dev = d.json()
            observed_version = dev.get("sw_version")
            if observed_version == target_version:
                finished = True
                break
            time.sleep(5.0)

        assert finished, (
            f"Device {dev_id} did not finish update to {target_version}. "
            f"initial={initial_version}, observed={observed_version}"
        )


def test_e2e_artifact_delete_removes_from_s3(ensure_services_ready: bool) -> None:
    with httpx2.Client(base_url=BASE_URL, follow_redirects=True, timeout=20.0) as client:
        token = auth_token(client)

        # Upload a fresh artifact with different version than previous one
        # so it's not referenced by any rollout
        swu_path = Path(__file__).resolve().parents[1] / "update-v1.1.0.swu"
        assert swu_path.exists(), f"Missing test artifact: {swu_path}"
        with swu_path.open("rb") as f:
            files = {"file": (swu_path.name, f, "application/octet-stream")}
            up_resp = client.put("/api/v1/software", files=files, headers={"Authorization": f"Bearer {token}"})
        assert up_resp.status_code == 200, up_resp.text
        sw_id = up_resp.json()["id"]

        # Find the uploaded item and its S3 key
        list_resp = client.get("/api/v1/software", headers={"Authorization": f"Bearer {token}"})
        assert list_resp.status_code == 200
        items = list_resp.json().get("software", [])
        sw = next(x for x in items if x["id"] == sw_id)
        sw_name = sw.get("name")
        assert (
            sw_name and isinstance(sw_name, str) and sw_name.startswith(f"s3://{S3_BUCKET}/")
        ), f"Artifact is not stored on S3 as expected, name={sw_name}"
        key = sw_name.replace(f"s3://{S3_BUCKET}/", "")

        s3c = boto3.client(
            "s3",
            endpoint_url=S3_URL,
            aws_access_key_id=S3_ACCESS_KEY,
            aws_secret_access_key=S3_SECRET_KEY,
        )

        # Sanity: it should exist before delete
        precheck_deadline = time.time() + 20
        last_exc = None
        while time.time() < precheck_deadline:
            try:
                s3c.head_object(Bucket=S3_BUCKET, Key=key)
                break
            except ClientError as e:
                last_exc = e
                time.sleep(1.0)
        else:
            raise AssertionError(f"Object not found in S3 before delete bucket={S3_BUCKET}, key={key}: {last_exc}")

        del_resp = client.request(
            "DELETE",
            "/api/v1/software",
            json={"software_ids": [sw_id]},
            headers={"Authorization": f"Bearer {token}"},
        )
        if del_resp.status_code != 200:
            print(f"Delete failed with status {del_resp.status_code}: {del_resp.text}")
        assert del_resp.status_code == 200, f"Delete failed: {del_resp.status_code} - {del_resp.text}"

        # Poll until object is gone from MinIO
        deadline = time.time() + 30
        deleted = False
        last_exc = None
        while time.time() < deadline:
            try:
                s3c.head_object(Bucket=S3_BUCKET, Key=key)
                # Still exists, wait and retry
                time.sleep(1.0)
            except ClientError as e:
                last_exc = e
                code = str(e.response.get("Error", {}).get("Code", ""))
                status = int(e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
                if status == 404 or code in ("404", "NotFound", "NoSuchKey"):
                    deleted = True
                    break
                time.sleep(1.0)
        assert deleted, f"S3 object still present after delete bucket={S3_BUCKET}, key={key}. Last error: {last_exc}"


# ---------------------
# Ranged streaming (S3StorageBackend.get_file_stream)
# ---------------------


def _s3_client() -> Any:
    return boto3.client(
        "s3",
        endpoint_url=S3_URL,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
    )


@pytest.mark.parametrize(
    "label, size, start",
    [
        ("empty", 0, 0),  # zero-byte object -> 416 InvalidRange -> empty stream
        ("sub_range", 64 * 1024, 0),  # smaller than one range -> single GetObject
        ("multi_range", 2_500_000, 0),  # larger than RANGE_REQUEST_SIZE -> offset-continuation loop
        ("resume_in_first_range", 2_500_000, 12345),  # resumed download -> tail only
        ("resume_past_first_range", 2_500_000, RANGE_REQUEST_SIZE + 12345),  # earlier ranges are not fetched
    ],
)
async def test_e2e_s3_stream_reassembles_ranges(ensure_services_ready: bool, label: str, size: int, start: int) -> None:
    """Ranged streaming reassembles bytes identically to the source, across object sizes and start offsets."""
    source = os.urandom(size)
    key = f"e2e-stream/{label}.bin"
    _s3_client().put_object(Bucket=S3_BUCKET, Key=key, Body=source)

    backend = S3StorageBackend(
        bucket=S3_BUCKET,
        endpoint_url=S3_URL,
        access_key_id=S3_ACCESS_KEY,
        secret_access_key=S3_SECRET_KEY,
    )
    uri = f"s3://{S3_BUCKET}/{key}"

    with patch.object(backend.s3_client, "get_object", wraps=backend.s3_client.get_object) as spy:
        streamed = b"".join([chunk async for chunk in backend.get_file_stream(uri, start)])

    assert streamed == source[start:], f"{label}: streamed {len(streamed)} bytes != source {len(source[start:])} bytes"

    # one GetObject per range from start (empty object still costs the single 416 probe)
    expected_calls = 1 if size == 0 else math.ceil((size - start) / RANGE_REQUEST_SIZE)
    assert (
        spy.call_count == expected_calls
    ), f"{label}: expected {expected_calls} ranged GetObject call(s), got {spy.call_count}"
    if size > RANGE_REQUEST_SIZE:
        assert spy.call_count > 1, f"{label}: object larger than a range must span multiple GetObject calls"
