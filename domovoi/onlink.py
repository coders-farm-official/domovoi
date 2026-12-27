"""Whether a global IPv6 address is on this server's own link.

Many home networks give every device a global IPv6 address, so "global" does
not mean "from the internet": a phone on the house Wi-Fi can have one. It is
home when it falls in the ``/64`` of a global address on one of the server's
own interfaces.

Read from the operating system (``psutil``, on Linux, WSL, macOS and Windows)
and kept for :data:`CACHE_SEC`, so a prefix the provider changes is picked up.
Tunnel interfaces are skipped: what is on the far side of a tunnel is not the
house. A prefix is always taken as ``/64``, the size a home subnet has, so an
address handed out as ``/128`` still names the right one.

What it can't see, and then answers no: a server with no global IPv6 of its
own, a house with several ``/64`` networks (another VLAN), and the Mac
install, whose core runs in a VM that doesn't hold the home prefix.

Stdlib plus psutil (read lazily); importable by both processes.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from typing import Any

log = logging.getLogger(__name__)

CACHE_SEC = 60.0
#: Interfaces that lead somewhere else (by the start of their name).
TUNNEL_PREFIXES = (
    "tun", "utun", "tap", "wg", "tailscale", "nordlynx", "zt", "sit", "he-ipv6",
    "ppp", "ipsec", "gif", "stf", "teredo", "isatap",
)
_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
_TEREDO = ipaddress.IPv6Network("2001::/32")

_clock = time.monotonic
_cache: tuple[float, frozenset[ipaddress.IPv6Network]] | None = None
_own_cache: tuple[float, frozenset[Any]] | None = None


def _global_prefix(address: str) -> ipaddress.IPv6Network | None:
    try:
        ip = ipaddress.IPv6Address(address.split("%", 1)[0])
    except ValueError:
        return None
    if ip not in _GLOBAL_UNICAST or ip.sixtofour is not None or ip in _TEREDO:
        return None
    return ipaddress.IPv6Network((int(ip) >> 64 << 64, 64))


def _read() -> frozenset[ipaddress.IPv6Network]:
    import psutil

    found = set()
    for name, addresses in psutil.net_if_addrs().items():
        if name.lower().startswith(TUNNEL_PREFIXES):
            continue
        for entry in addresses:
            if entry.family != socket.AF_INET6:
                continue
            prefix = _global_prefix(entry.address or "")
            if prefix is not None:
                found.add(prefix)
    return frozenset(found)


def prefixes() -> frozenset[ipaddress.IPv6Network]:
    """The server's own global ``/64`` networks. Empty when the interfaces
    can't be read, so nothing is taken for on-link by guess."""
    global _cache
    now = _clock()
    if _cache is not None and now - _cache[0] < CACHE_SEC:
        return _cache[1]
    try:
        found = _read()
    except Exception as e:  # noqa: BLE001 — psutil missing or refused
        log.warning("couldn't read this server's addresses: %s", type(e).__name__)
        found = frozenset()
    _cache = (now, found)
    return found


def is_on_link(address: ipaddress.IPv6Address) -> bool:
    return any(address in network for network in prefixes())


#: Docker's own networks (``br0`` is a household's bridge, not one of these).
_CONTAINER_BRIDGE = re.compile(r"docker[0-9]+|docker_gwbridge|br-[0-9a-f]{12}")


def _read_own() -> frozenset[Any]:
    import psutil

    found: set[Any] = set()
    for name, entries in psutil.net_if_addrs().items():
        bridge = _CONTAINER_BRIDGE.fullmatch(name) is not None
        for entry in entries:
            if entry.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            try:
                ip = ipaddress.ip_address((entry.address or "").split("%", 1)[0])
                mask = getattr(entry, "netmask", None)
                if bridge and entry.family == socket.AF_INET and mask:
                    found.add(ipaddress.ip_network(f"{ip}/{mask}", strict=False))
                    continue
                found.add(ipaddress.ip_network(str(ip)))
            except ValueError:
                continue
    return frozenset(found)


def is_this_server(address: str | None) -> bool:
    """Whether ``address`` is this server itself or one of its own
    containers: where a proxy running on it connects from."""
    global _own_cache
    try:
        ip = ipaddress.ip_address((address or "").split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    now = _clock()
    if _own_cache is None or now - _own_cache[0] >= CACHE_SEC:
        try:
            found = _read_own()
        except Exception as e:  # noqa: BLE001 — psutil missing or refused
            log.warning("couldn't read this server's addresses: %s", type(e).__name__)
            found = frozenset()
        _own_cache = (now, found)
    return any(ip in network for network in _own_cache[1])


def reset() -> None:
    """Tests: read the interfaces again."""
    global _cache, _own_cache
    _cache = None
    _own_cache = None
