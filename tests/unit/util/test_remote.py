import ipaddress
from typing import Any

import pytest

from goosebit.settings import config
from goosebit.util.remote import (
    RemoteSoftwareDisabledError,
    RemoteUrlError,
    is_forbidden_address,
    resolve_remote_url,
)


@pytest.mark.parametrize(
    "address",
    ["169.254.169.254", "fe80::1", "::ffff:169.254.169.254", "0.0.0.0", "::", "224.0.0.1", "ff02::1"],
)
def test_always_forbidden_addresses(address: str) -> None:
    assert is_forbidden_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "10.1.2.3", "192.168.1.1", "100.64.0.1", "fd00::1"])
def test_private_addresses_depend_on_setting(address: str, monkeypatch: Any) -> None:
    monkeypatch.setattr(config.remote_software, "allow_private_networks", True)
    assert not is_forbidden_address(ipaddress.ip_address(address))

    monkeypatch.setattr(config.remote_software, "allow_private_networks", False)
    assert is_forbidden_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["8.8.8.8", "2001:4860:4860::8888"])
def test_global_addresses_allowed(address: str, monkeypatch: Any) -> None:
    monkeypatch.setattr(config.remote_software, "allow_private_networks", False)
    assert not is_forbidden_address(ipaddress.ip_address(address))


@pytest.mark.asyncio
async def test_resolve_disabled(monkeypatch: Any) -> None:
    monkeypatch.setattr(config.remote_software, "enabled", False)
    with pytest.raises(RemoteSoftwareDisabledError):
        await resolve_remote_url("https://8.8.8.8/sw.swu")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["ftp://8.8.8.8/sw.swu", "http:///sw.swu", "http://8.8.8.8:99999/sw.swu", "http://[fe80::1]/sw.swu"],
)
async def test_resolve_rejects_invalid_urls(url: str) -> None:
    with pytest.raises(RemoteUrlError):
        await resolve_remote_url(url)


@pytest.mark.asyncio
async def test_resolve_ip_literal() -> None:
    target = await resolve_remote_url("https://8.8.8.8/sw.swu")
    assert target.host == "8.8.8.8"
    assert target.port == 443
    assert target.addresses == [ipaddress.ip_address("8.8.8.8")]
