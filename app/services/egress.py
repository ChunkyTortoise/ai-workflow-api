"""Decide where the http node may connect.

A workflow chooses the URL, so without a check it could read services that are only
reachable from this machine or network (loopback, private ranges, cloud metadata).
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket

import httpx

from app.config import settings

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Public-looking addresses that are cloud platform services.
_PLATFORM_ADDRESSES = frozenset({ipaddress.ip_address("168.63.129.16")})  # Azure
# IPv6 prefix that carries an IPv4 address in its last 32 bits (NAT64).
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedRequestError(Exception):
    """The workflow asked for a request this service will not make."""


def is_public(address: IPAddress) -> bool:
    """True only for globally routable unicast addresses."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return is_public(address.ipv4_mapped)
        if address.sixtofour:
            return is_public(address.sixtofour)
        if address in _NAT64:
            return is_public(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
        if address.is_site_local:  # fec0::/10, retired but still private
            return False
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and address not in _PLATFORM_ADDRESSES
    )


def _is_allowlisted(host: str, port: int) -> bool:
    name = f"[{host}]" if ":" in host else host
    allowed = {entry.strip().lower() for entry in settings.http_allowed_hosts}
    return name in allowed or f"{name}:{port}" in allowed


async def checked_addresses(url: httpx.URL) -> list[str] | None:
    """Resolve a URL's host and verify every address it resolves to.

    Returns the addresses to connect to, or None for an allowlisted host, which is
    connected to by name. Raises BlockedRequestError for a refused URL and OSError
    when the host does not resolve.
    """
    if url.scheme not in ("http", "https") or not url.host:
        raise BlockedRequestError("Blocked: only absolute http and https URLs are allowed")

    host = url.raw_host.decode("ascii").lower()
    port = url.port or (443 if url.scheme == "https" else 80)
    if _is_allowlisted(host, port):
        return None

    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(str(entry[4][0]) for entry in found))
    if not addresses or not all(is_public(ipaddress.ip_address(a)) for a in addresses):
        raise BlockedRequestError(
            f"Blocked: {host} is not a public address. "
            "Add it to HTTP_ALLOWED_HOSTS if the workflow is meant to reach it."
        )
    return addresses
