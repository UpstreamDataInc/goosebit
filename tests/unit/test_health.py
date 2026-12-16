from collections.abc import AsyncGenerator
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient


@pytest_asyncio.fixture(scope="function")
async def anonymous_client(test_app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    # probes do not authenticate
    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_health_live(anonymous_client: AsyncClient) -> None:
    response = await anonymous_client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_health_ready(anonymous_client: AsyncClient) -> None:
    response = await anonymous_client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


@pytest.mark.asyncio
async def test_health_ready_database_error(anonymous_client: AsyncClient, monkeypatch: Any) -> None:
    from goosebit import health

    class BrokenConnection:
        async def execute_query(self, query: str) -> None:
            raise ConnectionError("database down")

    monkeypatch.setattr(health, "_db_connection", lambda: BrokenConnection())

    response = await anonymous_client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "error"}

    # liveness does not depend on the database
    response = await anonymous_client.get("/health/live")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_health_ready_database_timeout(anonymous_client: AsyncClient, monkeypatch: Any) -> None:
    import asyncio

    from goosebit import health

    class SlowConnection:
        async def execute_query(self, query: str) -> None:
            await asyncio.sleep(10)

    monkeypatch.setattr(health, "_db_connection", lambda: SlowConnection())
    monkeypatch.setattr(health, "DB_CHECK_TIMEOUT", 0.1)

    response = await anonymous_client.get("/health/ready")
    assert response.status_code == 503
