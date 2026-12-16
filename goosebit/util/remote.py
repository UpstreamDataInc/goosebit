"""Validation and fetching of remote software URLs, guarding against server-side request forgery."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import anyio
import httpx2

from goosebit.settings import config

REMOTE_TIMEOUT = httpx2.Timeout(30.0)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class RemoteUrlError(ValueError):
    """Raised when a remote software URL is not acceptable."""


class RemoteSoftwareDisabledError(RemoteUrlError):
    """Raised when creating software from URLs is disabled."""


@dataclass(frozen=True)
class RemoteTarget:
    url: str
    host: str
    port: int
    addresses: list[IPAddress]


def is_forbidden_address(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    # link-local covers cloud metadata endpoints such as 169.254.169.254
    if address.is_link_local or address.is_multicast or address.is_unspecified:
        return True
    if not address.is_global and not config.remote_software.allow_private_networks:
        return True
    return False


async def resolve_remote_url(url: str) -> RemoteTarget:
    settings = config.remote_software
    if not settings.enabled:
        raise RemoteSoftwareDisabledError("Creating software from URLs is disabled")

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise RemoteUrlError("Only http and https URLs are supported")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        raise RemoteUrlError("URL contains an invalid port")
    host = parts.hostname
    if not host:
        raise RemoteUrlError("URL contains no host")

    allowed_hosts = {h.lower() for h in settings.allowed_hosts}
    if allowed_hosts and host.lower() not in allowed_hosts:
        raise RemoteUrlError("Host is not in the list of allowed hosts")

    try:
        infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise RemoteUrlError("Host cannot be resolved")

    addresses: list[IPAddress] = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise RemoteUrlError("Host cannot be resolved")
    # reject if any address is forbidden, the client could connect to either of them
    if any(is_forbidden_address(a) for a in addresses):
        raise RemoteUrlError("Host resolves to a forbidden address")

    return RemoteTarget(url=url, host=host, port=port, addresses=addresses)


@asynccontextmanager
async def stream_remote(target: RemoteTarget) -> AsyncIterator[httpx2.Response]:
    """Stream a GET response from the validated addresses only.

    The connection is pinned to the resolved addresses, so a second DNS lookup cannot redirect it
    to another host (DNS rebinding). Host header and TLS server name keep the original host name.
    Redirects are not followed.
    """
    parts = urlsplit(target.url)
    userinfo, _, host_port = parts.netloc.rpartition("@")
    userinfo = f"{userinfo}@" if userinfo else ""
    last_error: Exception | None = None

    async with httpx2.AsyncClient(timeout=REMOTE_TIMEOUT, follow_redirects=False) as client:
        for address in target.addresses:
            ip_host = f"[{address}]" if address.version == 6 else str(address)
            netloc = f"{userinfo}{ip_host}:{target.port}"
            pinned_url = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
            request = client.build_request(
                "GET", pinned_url, headers={"Host": host_port}, extensions={"sni_hostname": target.host}
            )
            try:
                response = await client.send(request, stream=True)
            except httpx2.ConnectError as e:
                last_error = e
                continue
            try:
                yield response
            finally:
                await response.aclose()
            return

    raise last_error or RemoteUrlError("Host cannot be reached")
