from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from goosebit.db.models import User


async def _login(app: Any, username: str, password: str) -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/login", data={"username": username, "password": password})


@pytest.mark.asyncio
async def test_login_unknown_user(test_app: Any) -> None:
    response = await _login(test_app, "unknown@goosebit.test", "x")
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password"


@pytest.mark.asyncio
async def test_login_disabled_user_wrong_password_does_not_reveal_state(test_app: Any) -> None:
    await User.filter(username="testing@goosebit.test").update(enabled=False)

    response = await _login(test_app, "testing@goosebit.test", "wrong")
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid username or password"


@pytest.mark.asyncio
async def test_login_disabled_user_correct_password(test_app: Any) -> None:
    await User.filter(username="testing@goosebit.test").update(enabled=False)

    response = await _login(test_app, "testing@goosebit.test", "test")
    assert response.status_code == 401
    assert "disabled" in response.json()["detail"]
