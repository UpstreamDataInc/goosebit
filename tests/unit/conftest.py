import pytest

from goosebit.settings import config


@pytest.fixture(autouse=True)
def default_login_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "standard_login_enabled", True)
    monkeypatch.setattr(config, "sso", None)
