from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.auth.permissions import GOOSEBIT_PERMISSIONS
from goosebit.users import create_user


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api/v1/download", "/ui/bff/download"])
async def test_download_requires_software_read(test_app: Any, test_data: Any, prefix: str) -> None:
    await create_user("devices@goosebit.test", "devices", [GOOSEBIT_PERMISSIONS["device"]["read"]()])
    software = test_data["software_release"]

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        response = await client.post("/login", data={"username": "devices@goosebit.test", "password": "devices"})
        assert response.status_code == 200
        token = response.json()["access_token"]

        response = await client.get(f"{prefix}/{software.id}", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
