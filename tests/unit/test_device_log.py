from typing import Any

import pytest

from goosebit.device_manager import LOG_TRUNCATED_MARKER, DeviceManager, _truncate_log
from goosebit.settings import config


def test_truncate_log_keeps_short_log() -> None:
    assert _truncate_log("a\nb\n", 100) == "a\nb\n"
    assert _truncate_log("a\nb\n", None) == "a\nb\n"


def test_truncate_log_keeps_newest_complete_lines() -> None:
    log = "".join(f"line {i}\n" for i in range(100))
    truncated = _truncate_log(log, 50)

    assert truncated.startswith(LOG_TRUNCATED_MARKER)
    body = truncated[len(LOG_TRUNCATED_MARKER) :]
    assert len(body) <= 50
    assert body.endswith("line 99\n")
    assert body.startswith("line ")  # no partial first line


@pytest.mark.asyncio
async def test_update_log_is_capped(test_data: dict[str, Any], monkeypatch: Any) -> None:
    monkeypatch.setattr(config, "device_log_max_size", 2000)
    device = test_data["device_rollout"]

    for _ in range(100):
        await DeviceManager.update_log(device, "x" * 100)

    assert device.last_log is not None
    assert len(device.last_log) <= 2000 + len(LOG_TRUNCATED_MARKER)
    assert device.last_log.startswith(LOG_TRUNCATED_MARKER)
