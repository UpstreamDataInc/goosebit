import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import anyio
import pytest
from httpx2 import AsyncClient

from goosebit.db.models import Software


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "post", "query"])
@pytest.mark.parametrize("direction", [None, "asc", "desc"])
async def test_list_software_upload_order(
    async_client: AsyncClient, test_data: dict[str, Any], method: str, direction: str | None
) -> None:
    oldest = datetime(2025, 1, 1, tzinfo=timezone.utc)
    entries = [test_data["software_release"], test_data["software_beta"], test_data["software_rc"]]
    for index, entry in enumerate(entries):
        await Software.filter(id=entry.id).update(created_at=oldest + timedelta(days=index))

    params: dict[str, Any] = {"start": 1, "length": 2}
    if direction:
        params["order"] = [{"name": "created_at", "dir": direction}]
    if method != "get":
        response = await async_client.request(method, "/ui/bff/software", json=params)
    else:
        params.pop("order", None)
        if direction:
            params.update({"order[0][name]": "created_at", "order[0][dir]": direction})
        response = await async_client.get("/ui/bff/software", params=params)

    assert response.status_code == 200
    result = response.json()
    rows = result["data"]
    assert len(rows) == 2
    if direction:
        expected = entries if direction == "asc" else list(reversed(entries))
        assert [row["id"] for row in rows] == [entry.id for entry in expected[1:]]
    timestamps = {entry.id: oldest + timedelta(days=index) for index, entry in enumerate(entries)}
    for row in rows:
        assert datetime.fromisoformat(row["created_at"]) == timestamps[row["id"]]
    assert result["recordsTotal"] == result["recordsFiltered"] == 3


@pytest.mark.asyncio
async def test_software_upload_column(async_client: AsyncClient) -> None:
    response = await async_client.get("/ui/bff/software/columns")
    assert response.status_code == 200
    column = next(column for column in response.json()["columns"] if column["data"] == "created_at")
    assert column["title"] == "Uploaded"
    assert column["name"] == "created_at"
    assert column["orderable"] is True


@pytest.mark.asyncio
async def test_list_software_version_asc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/software?order[0][dir]=asc&order[0][name]=version")

    assert response.status_code == 200
    software = response.json()["data"]
    assert len(software) == 3
    assert software[0]["version"] == test_data["software_beta"].version
    assert software[1]["version"] == test_data["software_rc"].version
    assert software[2]["version"] == test_data["software_release"].version


@pytest.mark.asyncio
async def test_list_software_version_desc(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/software?order[0][dir]=desc&order[0][name]=version")

    assert response.status_code == 200
    software = response.json()["data"]
    assert len(software) == 3
    assert software[0]["version"] == test_data["software_release"].version
    assert software[1]["version"] == test_data["software_rc"].version
    assert software[2]["version"] == test_data["software_beta"].version


@pytest.mark.asyncio
async def test_software_update_timeout_column(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    response = await async_client.get("/ui/bff/software/columns")
    assert response.status_code == 200
    column = next(column for column in response.json()["columns"] if column["data"] == "update_timeout")
    assert column["title"] == "Timeout (s)"

    response = await async_client.get("/ui/bff/software")
    assert all(row["update_timeout"] == 600 for row in response.json()["data"])


@pytest.mark.asyncio
async def test_list_software_ignores_unknown_column_filter(
    async_client: AsyncClient, test_data: dict[str, Any]
) -> None:
    # column names are used as ORM paths; relations to other tables must not be filterable
    params = {
        "columns[0][data]": "name",
        "columns[0][name]": "compatibility__devices__auth_token",
        "columns[0][search][value]": "no-such-token",
    }
    response = await async_client.get("/ui/bff/software", params=params)

    assert response.status_code == 200
    result = response.json()
    assert result["recordsTotal"] == result["recordsFiltered"] == 3


@pytest.mark.asyncio
async def test_list_software_known_column_filter(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    params = {
        "columns[0][data]": "version",
        "columns[0][name]": "version",
        "columns[0][search][value]": "beta",
    }
    response = await async_client.get("/ui/bff/software", params=params)

    assert response.status_code == 200
    result = response.json()
    assert result["recordsTotal"] == 3
    assert result["recordsFiltered"] == 1
    assert [row["id"] for row in result["data"]] == [test_data["software_beta"].id]


async def _read_test_file(name: str) -> bytes:
    resolved = await anyio.Path(__file__).resolve()
    path = resolved.parents[3] / "api" / "v1" / "software" / name
    return await path.read_bytes()


async def _put_chunk(
    async_client: AsyncClient, content: bytes, init: bool, done: bool, upload_id: str | None = None
) -> Any:
    data = {"init": str(init).lower(), "done": str(done).lower(), "filename": "image.swu"}
    if upload_id is not None:
        data["upload_id"] = upload_id
    return await async_client.put("/ui/bff/software", data=data, files={"chunk": ("blob", content)})


@pytest.mark.asyncio
async def test_upload_in_chunks(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    content = await _read_test_file("software-header.swu")
    half = len(content) // 2

    response = await _put_chunk(async_client, content[:half], init=True, done=False)
    assert response.status_code == 200
    upload_id = response.json()["upload_id"]

    response = await _put_chunk(async_client, content[half:], init=False, done=True, upload_id=upload_id)
    assert response.status_code == 200
    assert await Software.all().count() == 4

    # temporary file is removed after the upload
    response = await _put_chunk(async_client, b"", init=False, done=True, upload_id=upload_id)
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_concurrent_uploads_with_same_filename(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    first = await _read_test_file("software-header.swu")
    second = await _read_test_file("software-header-2.swu")
    first_half = len(first) // 2
    second_half = len(second) // 2

    # interleave the chunks of two uploads that use the same file name
    response = await _put_chunk(async_client, first[:first_half], init=True, done=False)
    first_id = response.json()["upload_id"]
    response = await _put_chunk(async_client, second[:second_half], init=True, done=False)
    second_id = response.json()["upload_id"]
    assert first_id != second_id

    response = await _put_chunk(async_client, first[first_half:], init=False, done=True, upload_id=first_id)
    assert response.status_code == 200
    response = await _put_chunk(async_client, second[second_half:], init=False, done=True, upload_id=second_id)
    assert response.status_code == 200

    assert await Software.all().count() == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upload_id", "status"),
    [(None, 400), ("../../etc/passwd", 400), ("ABC", 400), ("0123456789abcdef0123456789abcdef", 404)],
)
async def test_upload_chunk_requires_valid_upload_id(
    async_client: AsyncClient, test_data: dict[str, Any], upload_id: str | None, status: int
) -> None:
    response = await _put_chunk(async_client, b"data", init=False, done=False, upload_id=upload_id)
    assert response.status_code == status


@pytest.mark.asyncio
async def test_upload_removes_stale_temporary_files(async_client: AsyncClient, test_data: dict[str, Any]) -> None:
    from goosebit.storage import storage
    from goosebit.ui.bff.software.routes import UPLOAD_MAX_IDLE

    temp_dir = anyio.Path(await storage.get_temp_dir())
    stale = temp_dir / "upload-0123456789abcdef0123456789abcdef.tmp"
    active = temp_dir / "upload-fedcba9876543210fedcba9876543210.tmp"
    await stale.write_bytes(b"stale")
    await active.write_bytes(b"active")
    old = time.time() - UPLOAD_MAX_IDLE - 10
    os.utime(stale, (old, old))

    response = await _put_chunk(async_client, b"data", init=True, done=False)
    assert response.status_code == 200

    assert not await stale.exists()
    assert await active.exists()
    await active.unlink()
    await (temp_dir / f"upload-{response.json()['upload_id']}.tmp").unlink()
